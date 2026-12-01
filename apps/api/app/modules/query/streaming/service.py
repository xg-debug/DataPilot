from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional

from fastapi import status
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import encrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.storage import ObjectStorage, StorageObjectNotFoundError, build_owner_object_key
from app.modules.datasets.models import Dataset
from app.modules.datasets.service import get_owned_dataset, parse_uuid
from app.modules.query.concurrency import QueryConcurrencyManager
from app.modules.query.evidence.few_shot import retrieve_few_shot_examples
from app.modules.query.evidence.react_tools import BoundedReActAgent
from app.modules.query.execution.executor import MySQLQueryRunner, execute_readonly_sql
from app.modules.query.execution.result_processor import (
    process_execution_result,
    redact_sql_for_display,
)
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s0_compiler import S0Compiler
from app.modules.query.generators.s1_direct import LLMClient, S1DirectGenerator
from app.modules.query.generators.s2_plan_first import S2PlanFirstGenerator
from app.modules.query.generators.s3_divide_conquer import S3DivideConquerGenerator
from app.modules.query.models import (
    ExportJob,
    QueryAttempt,
    QueryClarification,
    QueryExecution,
    QueryPlanVersion,
    QueryResult,
    QuerySession,
    QueryTurn,
)
from app.modules.query.planner.plan_patch import (
    apply_plan_patch,
    enrich_followup_value_filter,
)
from app.modules.query.planner.service import (
    PlanningOutcome,
    build_planner_context,
    resolve_query_plan,
)
from app.modules.query.routing.recovery import StrategyName, decide_recovery
from app.modules.query.routing.router import choose_strategy
from app.modules.query.schemas import (
    ClarifyRequest,
    QueryStreamRequest,
    ResolvedQueryPlan,
    SessionCreateRequest,
    SQLCandidate,
)


def _format_sse(event_name: str, payload: Dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _dataset_dialect(db: Session, dataset: Dataset) -> str:
    if dataset.source_type == "MYSQL":
        return "mysql"
    return db.get_bind().dialect.name


def _serialize_session(sess: QuerySession, dataset_name: Optional[str] = None) -> Dict[str, Any]:
    return {
        "id": str(sess.id),
        "dataset_id": str(sess.dataset_id),
        "dataset_name": dataset_name,
        "title": sess.title,
        "created_at": sess.created_at.isoformat(),
        "updated_at": sess.updated_at.isoformat(),
    }


def create_session(
    db: Session,
    *,
    owner_id: uuid.UUID,
    payload: SessionCreateRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, payload.dataset_id)
    if dataset.status != "AVAILABLE":
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前数据集尚未就绪或状态异常，无法创建分析会话。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    sess = QuerySession(
        owner_id=owner_id,
        dataset_id=dataset.id,
        title=(payload.title or f"{dataset.name} · 分析").strip()[:200],
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return _serialize_session(sess, dataset_name=dataset.name)


def list_sessions(db: Session, *, owner_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = db.execute(
        select(QuerySession, Dataset.name)
        .join(Dataset, QuerySession.dataset_id == Dataset.id)
        .where(
            QuerySession.owner_id == owner_id,
            QuerySession.deleted_at.is_(None),
        )
        .order_by(desc(QuerySession.updated_at))
    ).all()
    return [_serialize_session(sess, dataset_name=ds_name) for sess, ds_name in rows]


def _get_owned_session(db: Session, owner_id: uuid.UUID, session_id: str) -> QuerySession:
    sid = parse_uuid(session_id, ErrorCode.NOT_FOUND, "分析会话不存在。")
    sess = db.scalar(
        select(QuerySession).where(
            QuerySession.id == sid,
            QuerySession.owner_id == owner_id,
            QuerySession.deleted_at.is_(None),
        )
    )
    if sess is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="分析会话不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return sess


def get_session_detail(db: Session, *, owner_id: uuid.UUID, session_id: str) -> Dict[str, Any]:
    sess = _get_owned_session(db, owner_id, session_id)
    dataset = db.scalar(select(Dataset).where(Dataset.id == sess.dataset_id))
    turns = db.scalars(
        select(QueryTurn)
        .where(QueryTurn.session_id == sess.id)
        .order_by(QueryTurn.created_at.asc())
    ).all()

    turn_items: List[Dict[str, Any]] = []
    for turn in turns:
        latest_plan = db.scalar(
            select(QueryPlanVersion)
            .where(QueryPlanVersion.turn_id == turn.id)
            .order_by(QueryPlanVersion.version_no.desc())
        )
        clar = db.scalar(
            select(QueryClarification)
            .where(QueryClarification.turn_id == turn.id)
            .order_by(QueryClarification.created_at.desc())
        )
        res = db.scalar(
            select(QueryResult)
            .where(QueryResult.turn_id == turn.id)
            .order_by(QueryResult.created_at.desc())
        )
        res_exec = (
            db.scalar(select(QueryExecution).where(QueryExecution.id == res.execution_id))
            if (res is not None and res.execution_id is not None)
            else None
        )
        turn_items.append(
            {
                "id": str(turn.id),
                "question": turn.question,
                "parent_turn_id": str(turn.parent_turn_id) if turn.parent_turn_id else None,
                "status": turn.status,
                "created_at": turn.created_at.isoformat(),
                "plan_version": latest_plan.version_no if latest_plan else None,
                "is_temporary_metric": latest_plan.is_temporary_metric if latest_plan else False,
                "plan_summary": latest_plan.plan_json if latest_plan else None,
                "clarification": (
                    {
                        "id": str(clar.id),
                        "clarification_type": clar.clarification_type,
                        "question_text": clar.question_text,
                        "options": clar.options_json,
                        "answer_text": clar.answer_text,
                        "status": clar.status,
                    }
                    if clar
                    else None
                ),
                "result": (
                    {
                        "result_id": str(res.id),
                        "execution_id": str(res.execution_id) if res.execution_id else None,
                        "row_count": res.row_count,
                        "schema": res.schema_json,
                        "preview_rows": res.preview_rows_json,
                        "chart_recommendation": res.chart_recommendation_json,
                        "sql_redacted": res_exec.sql_redacted if res_exec else "",
                        "duration_ms": res_exec.duration_ms if res_exec else None,
                    }
                    if res
                    else None
                ),
            }
        )

    out = _serialize_session(sess, dataset_name=dataset.name if dataset else None)
    out["turns"] = turn_items
    return out


def list_turn_plan_versions(
    db: Session,
    *,
    owner_id: uuid.UUID,
    session_id: str,
    turn_id: str,
) -> Dict[str, Any]:
    sess = _get_owned_session(db, owner_id, session_id)
    tid = parse_uuid(turn_id, ErrorCode.NOT_FOUND, "查询轮次不存在。")
    turn = db.scalar(
        select(QueryTurn).where(QueryTurn.id == tid, QueryTurn.session_id == sess.id)
    )
    if turn is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轮次不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    versions = db.scalars(
        select(QueryPlanVersion)
        .where(QueryPlanVersion.turn_id == turn.id)
        .order_by(QueryPlanVersion.version_no.asc())
    ).all()
    return {
        "session_id": str(sess.id),
        "turn_id": str(turn.id),
        "items": [
            {
                "id": str(v.id),
                "version_no": v.version_no,
                "plan": v.plan_json,
                "is_temporary_metric": v.is_temporary_metric,
                "schema_revision": v.schema_revision,
                "semantic_revision": v.semantic_revision,
                "created_at": v.created_at.isoformat(),
            }
            for v in versions
        ],
    }


def delete_session(
    db: Session,
    *,
    owner_id: uuid.UUID,
    session_id: str,
    concurrency: QueryConcurrencyManager,
    storage: Optional[ObjectStorage] = None,
) -> Dict[str, Any]:
    """Soft-delete session and scrub exclusive results/exports without deleting SavedAnalysis (AC-34)."""
    sess = _get_owned_session(db, owner_id, session_id)
    now = datetime.now(timezone.utc)
    sess.deleted_at = now

    active_turns = db.scalars(
        select(QueryTurn).where(
            QueryTurn.session_id == sess.id,
            QueryTurn.status.in_(["CREATED", "RUNNING", "WAITING_CLARIFICATION"]),
        )
    ).all()
    for t in active_turns:
        t.status = "CANCELLED"
        concurrency.mark_cancelled(t.id)
    active_attempts = db.scalars(
        select(QueryAttempt).where(
            QueryAttempt.session_id == sess.id,
            QueryAttempt.status.in_(["CREATED", "RUNNING", "WAITING_CLARIFICATION"]),
        )
    ).all()
    for a in active_attempts:
        a.status = "CANCELLED"
        a.cancelled_at = now
        a.ended_at = now
        concurrency.mark_cancelled(a.id)

    # Scrub session-exclusive results, exports, and execution bind params without touching SavedAnalysis
    session_results = db.scalars(
        select(QueryResult).where(QueryResult.session_id == sess.id)
    ).all()
    result_ids = [r.id for r in session_results]
    for r in session_results:
        if r.result_location and storage is not None:
            try:
                storage.delete_object(r.result_location)
            except StorageObjectNotFoundError:
                pass
        r.result_location = None
        r.preview_rows_json = []

    if result_ids:
        exports = db.scalars(
            select(ExportJob).where(ExportJob.result_id.in_(result_ids))
        ).all()
        for ej in exports:
            if ej.file_object_key and storage is not None:
                try:
                    storage.delete_object(ej.file_object_key)
                except StorageObjectNotFoundError:
                    pass
            ej.file_object_key = None
            ej.status = "DELETED"

    execs = db.scalars(
        select(QueryExecution)
        .join(QueryAttempt, QueryExecution.attempt_id == QueryAttempt.id)
        .where(QueryAttempt.session_id == sess.id)
    ).all()
    for ex in execs:
        ex.bind_params_ciphertext = None
        ex.sql_redacted = "[CLEARED_ON_SESSION_DELETE]"

    db.commit()
    return {"deleted": True, "session_id": str(sess.id)}


def _is_attempt_cancelled(
    db: Session,
    *,
    concurrency: QueryConcurrencyManager,
    turn_id: uuid.UUID,
    attempt_id: uuid.UUID,
) -> bool:
    if concurrency.is_cancelled(turn_id, attempt_id):
        return True
    db.expire_all()
    att = db.scalar(select(QueryAttempt).where(QueryAttempt.id == attempt_id))
    return att is not None and (att.status == "CANCELLED" or att.cancelled_at is not None)


def _mark_cancelled_records(db: Session, turn: QueryTurn, attempt: QueryAttempt) -> None:
    now = datetime.now(timezone.utc)
    turn.status = "CANCELLED"
    attempt.status = "CANCELLED"
    attempt.cancelled_at = now
    attempt.ended_at = now
    db.commit()


def _generate_candidate_for_strategy(
    *,
    strategy: StrategyName,
    question: str,
    plan: ResolvedQueryPlan,
    context: Any,
    llm_client: LLMClient,
    few_shot_examples: List[Dict[str, Any]],
    evidence_notes: List[Dict[str, Any]],
    previous_error: Optional[str] = None,
    previous_sql: Optional[str] = None,
) -> SQLCandidate:
    if strategy == "S0":
        return S0Compiler.compile_sql(plan, context)
    if strategy == "S2":
        return S2PlanFirstGenerator(llm_client).generate(
            question=question,
            plan=plan,
            context=context,
            previous_error=previous_error,
            previous_sql=previous_sql,
            few_shot_examples=few_shot_examples,
            evidence_notes=evidence_notes,
        )
    if strategy == "S3":
        return S3DivideConquerGenerator(llm_client).generate(
            question=question,
            plan=plan,
            context=context,
            previous_error=previous_error,
            previous_sql=previous_sql,
            few_shot_examples=few_shot_examples,
            evidence_notes=evidence_notes,
        )
    return S1DirectGenerator(llm_client).generate(
        question=question,
        plan=plan,
        context=context,
        previous_error=previous_error,
        previous_sql=previous_sql,
        few_shot_examples=few_shot_examples,
        evidence_notes=evidence_notes,
    )


def _execute_plan_and_stream(
    db: Session,
    *,
    owner_id: uuid.UUID,
    sess: QuerySession,
    dataset: Dataset,
    turn: QueryTurn,
    attempt: QueryAttempt,
    plan_version: Optional[QueryPlanVersion],
    outcome: PlanningOutcome,
    initial_strategy: StrategyName,
    initial_candidate: Optional[SQLCandidate],
    llm_client: LLMClient,
    mysql_runner: MySQLQueryRunner,
    storage: ObjectStorage,
    concurrency: QueryConcurrencyManager,
    few_shot_examples: Optional[List[Dict[str, Any]]] = None,
    react_agent: Optional[BoundedReActAgent] = None,
    is_clarify_resume: bool = False,
) -> Iterator[str]:
    settings = get_settings()
    active_few_shot = list(few_shot_examples or [])
    active_react = react_agent or BoundedReActAgent(outcome.context)
    try:
        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "理解问题" if not is_clarify_resume else "应用澄清口径",
                "progress": 20,
            },
        )

        if _is_attempt_cancelled(db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id):
            _mark_cancelled_records(db, turn, attempt)
            yield _format_sse(
                "cancelled",
                {"turn_id": str(turn.id), "attempt_id": str(attempt.id), "status": "CANCELLED"},
            )
            return

        # Clarification needed?
        if outcome.clarification is not None:
            clar = QueryClarification(
                turn_id=turn.id,
                attempt_id=attempt.id,
                clarification_type=outcome.clarification.clarification_type,
                question_text=outcome.clarification.question_text,
                options_json=outcome.clarification.options,
                status="PENDING",
            )
            turn.status = "WAITING_CLARIFICATION"
            attempt.status = "WAITING_CLARIFICATION"
            db.add(clar)
            db.commit()
            db.refresh(clar)
            yield _format_sse(
                "clarification",
                {
                    "turn_id": str(turn.id),
                    "attempt_id": str(attempt.id),
                    "clarification_id": str(clar.id),
                    "clarification_type": clar.clarification_type,
                    "question": clar.question_text,
                    "options": clar.options_json,
                    "status": "WAITING_CLARIFICATION",
                },
            )
            return

        assert outcome.plan is not None and plan_version is not None
        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "规划查询口径",
                "progress": 40,
            },
        )

        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "生成只读SQL",
                "progress": 60,
            },
        )

        candidate = initial_candidate
        current_strategy: StrategyName = initial_strategy
        max_repairs = settings.max_sql_repairs
        last_error_code = ErrorCode.SQL_GENERATION_FAILED
        last_error_message = "SQL 生成或执行失败。"
        last_sql = candidate.sql if candidate else ""

        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "安全校验与执行",
                "progress": 80,
            },
        )

        for repair_round in range(max_repairs + 1):
            if _is_attempt_cancelled(
                db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id
            ):
                _mark_cancelled_records(db, turn, attempt)
                yield _format_sse(
                    "cancelled",
                    {"turn_id": str(turn.id), "attempt_id": str(attempt.id), "status": "CANCELLED"},
                )
                return

            if candidate is None:
                try:
                    candidate = _generate_candidate_for_strategy(
                        strategy=current_strategy,
                        question=turn.question,
                        plan=outcome.plan,
                        context=outcome.context,
                        llm_client=llm_client,
                        few_shot_examples=active_few_shot,
                        evidence_notes=active_react.trace.evidence_notes,
                        previous_error=last_error_message,
                        previous_sql=last_sql,
                    )
                except AppError as exc:
                    last_error_code = exc.code
                    last_error_message = exc.message
                    break

            last_sql = candidate.sql
            redacted = redact_sql_for_display(candidate.sql)
            cipher_params = encrypt_secret(
                json.dumps(candidate.params, ensure_ascii=False, default=str)
            )
            artifact: Dict[str, Any] = {
                "few_shot_example_ids": [ex["id"] for ex in active_few_shot],
                "react_batches_used": active_react.trace.batches_used,
                "react_tool_calls": active_react.trace.calls,
            }
            if candidate.construction_plan:
                artifact["construction_plan"] = candidate.construction_plan
            if candidate.subtask_dag:
                artifact["subtask_dag"] = candidate.subtask_dag

            execution_rec = QueryExecution(
                attempt_id=attempt.id,
                plan_version_id=plan_version.id,
                repair_round=repair_round,
                strategy=current_strategy,
                sql_redacted=redacted,
                bind_params_ciphertext=cipher_params,
                strategy_artifact_json=artifact,
                status="RUNNING",
            )
            db.add(execution_rec)
            db.commit()
            db.refresh(execution_rec)

            try:
                guard_res = validate_sql_candidate(
                    candidate.sql,
                    candidate.params,
                    outcome.context,
                    max_rows_limit=settings.result_cache_max_rows,
                )
                execution_rec.sql_redacted = redact_sql_for_display(guard_res.safe_sql)
                exec_out = execute_readonly_sql(
                    db,
                    context=outcome.context,
                    attempt_id=attempt.id,
                    safe_sql=guard_res.safe_sql,
                    params=guard_res.params,
                    mysql_runner=mysql_runner,
                )

                if _is_attempt_cancelled(
                    db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id
                ):
                    execution_rec.status = "CANCELLED"
                    _mark_cancelled_records(db, turn, attempt)
                    yield _format_sse(
                        "cancelled",
                        {
                            "turn_id": str(turn.id),
                            "attempt_id": str(attempt.id),
                            "status": "CANCELLED",
                        },
                    )
                    return

                processed = process_execution_result(
                    exec_out.columns,
                    exec_out.rows,
                    preview_limit=settings.result_initial_rows,
                )

                result_id = uuid.uuid4()
                result_location: Optional[str] = None
                if processed["full_payload_bytes"] is not None:
                    result_location = build_owner_object_key(
                        owner_id, "exports", result_id, f"{result_id}.json"
                    )
                    storage.put_object(
                        result_location,
                        processed["full_payload_bytes"],
                        content_type="application/json",
                    )

                now = datetime.now(timezone.utc)
                execution_rec.status = "SUCCEEDED"
                execution_rec.duration_ms = exec_out.duration_ms
                execution_rec.rows_returned = processed["row_count"]

                res_row = QueryResult(
                    id=result_id,
                    execution_id=execution_rec.id,
                    owner_id=owner_id,
                    dataset_id=dataset.id,
                    session_id=sess.id,
                    turn_id=turn.id,
                    result_location=result_location,
                    schema_json=processed["schema"],
                    preview_rows_json=processed["preview_rows"],
                    chart_recommendation_json=processed["chart_recommendation"],
                    row_count=processed["row_count"],
                    source_dataset_version_id=exec_out.version_id,
                    is_full_snapshot=True,
                    expires_at=now + timedelta(days=7),
                )
                turn.status = "SUCCEEDED"
                attempt.status = "SUCCEEDED"
                attempt.ended_at = now
                db.add(res_row)
                db.commit()

                yield _format_sse(
                    "stage",
                    {
                        "turn_id": str(turn.id),
                        "attempt_id": str(attempt.id),
                        "stage": "整理分析结果",
                        "progress": 100,
                    },
                )
                yield _format_sse(
                    "result",
                    {
                        "turn_id": str(turn.id),
                        "attempt_id": str(attempt.id),
                        "execution_id": str(execution_rec.id),
                        "result_id": str(res_row.id),
                        "status": "SUCCEEDED",
                        "row_count": res_row.row_count,
                        "schema": res_row.schema_json,
                        "preview_rows": res_row.preview_rows_json,
                        "chart_recommendation": res_row.chart_recommendation_json,
                        "sql_redacted": execution_rec.sql_redacted,
                        "duration_ms": exec_out.duration_ms,
                        "plan_version": plan_version.version_no,
                        "is_temporary_metric": plan_version.is_temporary_metric,
                        "basis": outcome.basis,
                    },
                )
                return

            except AppError as exc:
                execution_rec.status = "FAILED"
                execution_rec.error_code = exc.code
                execution_rec.error_message = exc.message
                db.commit()
                last_error_code = exc.code
                last_error_message = exc.message
                candidate = None

                decision = decide_recovery(
                    exc,
                    current_strategy=current_strategy,
                    repair_round=repair_round,
                    max_repairs=max_repairs,
                    react_batches_used=active_react.trace.batches_used,
                    max_react_batches=active_react.max_batches,
                )
                if not decision.should_retry:
                    break

                if decision.trigger_react and outcome.plan.base_table_id in outcome.context.tables_by_id:
                    try:
                        active_react.collect_evidence_batch(
                            [
                                {"tool": "get_table_schema", "table": outcome.plan.base_table_id},
                                {"tool": "get_relation_info", "table": outcome.plan.base_table_id},
                            ],
                            db=db,
                            attempt_id=attempt.id,
                            mysql_runner=mysql_runner,
                        )
                    except AppError:
                        pass
                current_strategy = decision.next_strategy

        now = datetime.now(timezone.utc)
        turn.status = "FAILED"
        attempt.status = "FAILED"
        attempt.ended_at = now
        attempt.error_code = last_error_code
        attempt.error_message = last_error_message
        db.commit()
        yield _format_sse(
            "error",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "status": "FAILED",
                "error_code": last_error_code,
                "message": last_error_message,
            },
        )
    finally:
        concurrency.release(user_id=owner_id, session_id=sess.id, attempt_id=attempt.id)


def _prepare_initial_candidate(
    *,
    db: Session,
    dataset: Dataset,
    outcome: PlanningOutcome,
    question: str,
    llm_client: LLMClient,
    react_agent: BoundedReActAgent,
) -> tuple[StrategyName, Optional[SQLCandidate], List[Dict[str, Any]]]:
    if outcome.clarification is not None or outcome.plan is None:
        return "S0", None, []
    s0_ok = S0Compiler.supports(
        outcome.plan, outcome.context, needs_freeform_s1=outcome.needs_freeform_s1
    )
    strategy: StrategyName = choose_strategy(
        outcome.plan,
        s0_supported=s0_ok,
        question=question,
        context=outcome.context,
    )
    if strategy == "S0":
        return "S0", S0Compiler.compile_sql(outcome.plan, outcome.context), []

    few_shot_examples = retrieve_few_shot_examples(
        db,
        dataset_id=dataset.id,
        dialect=outcome.context.dialect,
        question=question,
        plan=outcome.plan,
    )
    cand = _generate_candidate_for_strategy(
        strategy=strategy,
        question=question,
        plan=outcome.plan,
        context=outcome.context,
        llm_client=llm_client,
        few_shot_examples=few_shot_examples,
        evidence_notes=react_agent.trace.evidence_notes,
    )
    return strategy, cand, few_shot_examples


def prepare_and_stream_query(
    db: Session,
    *,
    owner_id: uuid.UUID,
    payload: QueryStreamRequest,
    llm_client: LLMClient,
    mysql_runner: MySQLQueryRunner,
    storage: ObjectStorage,
    concurrency: QueryConcurrencyManager,
) -> StreamingResponse:
    settings = get_settings()
    sess = _get_owned_session(db, owner_id, payload.session_id)
    dataset = get_owned_dataset(db, owner_id, payload.dataset_id)
    if sess.dataset_id != dataset.id:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前会话绑定数据集与请求参数不一致。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if dataset.status != "AVAILABLE":
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前数据集尚未就绪或状态异常，无法发起查询。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    # Idempotency replay guard for duplicate client_request_id if a succeeded turn exists
    existing_turn = db.scalar(
        select(QueryTurn).where(
            QueryTurn.owner_id == owner_id,
            QueryTurn.session_id == sess.id,
            QueryTurn.client_request_id == payload.client_request_id,
        )
    )
    if existing_turn is not None and existing_turn.status == "SUCCEEDED":
        res_row = db.scalar(
            select(QueryResult).where(QueryResult.turn_id == existing_turn.id)
        )
        exec_row = (
            db.scalar(select(QueryExecution).where(QueryExecution.id == res_row.execution_id))
            if res_row
            else None
        )
        plan_row = db.scalar(
            select(QueryPlanVersion)
            .where(QueryPlanVersion.turn_id == existing_turn.id)
            .order_by(QueryPlanVersion.version_no.desc())
        )
        if res_row is not None:
            def _replay() -> Iterator[str]:
                yield _format_sse(
                    "result",
                    {
                        "turn_id": str(existing_turn.id),
                        "result_id": str(res_row.id),
                        "status": "SUCCEEDED",
                        "row_count": res_row.row_count,
                        "schema": res_row.schema_json,
                        "preview_rows": res_row.preview_rows_json,
                        "chart_recommendation": res_row.chart_recommendation_json,
                        "sql_redacted": exec_row.sql_redacted if exec_row else "",
                        "plan_version": plan_row.version_no if plan_row else 1,
                        "is_temporary_metric": plan_row.is_temporary_metric if plan_row else False,
                        "basis": ["命中幂等请求重放结果"],
                    },
                )

            return StreamingResponse(_replay(), media_type="text/event-stream")

    # Determine previous turn's plan for multi-turn follow-up inheritance (AC-20)
    prev_plan: Optional[ResolvedQueryPlan] = None
    prev_turn = db.scalar(
        select(QueryTurn)
        .where(QueryTurn.session_id == sess.id, QueryTurn.status == "SUCCEEDED")
        .order_by(desc(QueryTurn.created_at))
    )
    if prev_turn is not None:
        prev_plan_row = db.scalar(
            select(QueryPlanVersion)
            .where(QueryPlanVersion.turn_id == prev_turn.id)
            .order_by(desc(QueryPlanVersion.version_no))
        )
        if prev_plan_row is not None:
            prev_plan = ResolvedQueryPlan.model_validate(prev_plan_row.plan_json)

    turn = QueryTurn(
        session_id=sess.id,
        owner_id=owner_id,
        dataset_id=dataset.id,
        question=payload.question.strip(),
        parent_turn_id=prev_turn.id if prev_turn else None,
        status="RUNNING",
        client_request_id=payload.client_request_id,
    )
    db.add(turn)
    db.flush()

    attempt = QueryAttempt(
        turn_id=turn.id,
        session_id=sess.id,
        owner_id=owner_id,
        attempt_no=1,
        status="RUNNING",
    )
    db.add(attempt)
    db.flush()

    concurrency.try_acquire(
        db,
        user_id=owner_id,
        session_id=sess.id,
        attempt_id=attempt.id,
        max_active_per_user=settings.max_active_query_per_user,
    )

    try:
        dialect = _dataset_dialect(db, dataset)
        if payload.plan_patch is not None:
            if prev_plan is None:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="当前会话尚未产生可修订的分析计划，请先发起首轮问数。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            ctx = build_planner_context(db, dataset, dialect)
            patched_plan, patch_basis = apply_plan_patch(
                base_plan=prev_plan,
                patch=payload.plan_patch,
                context=ctx,
                latest_version=prev_plan.plan_version,
            )
            outcome = PlanningOutcome(
                plan=patched_plan,
                context=ctx,
                clarification=None,
                needs_freeform_s1=False,
                basis=patch_basis,
            )
            react_agent = BoundedReActAgent(outcome.context)
        else:
            outcome = resolve_query_plan(
                db,
                dataset=dataset,
                dialect=dialect,
                question=turn.question,
                previous_plan=prev_plan,
            )
            react_agent = BoundedReActAgent(outcome.context)
            if outcome.clarification is None and outcome.plan is not None:
                outcome.plan = enrich_followup_value_filter(
                    question=turn.question,
                    previous_plan=prev_plan,
                    resolved_plan=outcome.plan,
                    context=outcome.context,
                    basis=outcome.basis,
                    db=db,
                    attempt_id=attempt.id,
                    mysql_runner=mysql_runner,
                    react_agent=react_agent,
                )

        plan_version: Optional[QueryPlanVersion] = None
        if outcome.plan is not None:
            plan_version = QueryPlanVersion(
                turn_id=turn.id,
                version_no=outcome.plan.plan_version,
                plan_json=outcome.plan.model_dump(mode="json"),
                is_temporary_metric=outcome.plan.is_temporary_metric,
                schema_revision=dataset.schema_revision,
                semantic_revision=dataset.semantic_revision,
            )
            db.add(plan_version)

        initial_strategy, initial_candidate, few_shot_examples = _prepare_initial_candidate(
            db=db,
            dataset=dataset,
            outcome=outcome,
            question=turn.question,
            llm_client=llm_client,
            react_agent=react_agent,
        )
        db.commit()
    except Exception:
        concurrency.release(user_id=owner_id, session_id=sess.id, attempt_id=attempt.id)
        db.rollback()
        raise

    stream_iter = _execute_plan_and_stream(
        db,
        owner_id=owner_id,
        sess=sess,
        dataset=dataset,
        turn=turn,
        attempt=attempt,
        plan_version=plan_version,
        outcome=outcome,
        initial_strategy=initial_strategy,
        initial_candidate=initial_candidate,
        llm_client=llm_client,
        mysql_runner=mysql_runner,
        storage=storage,
        concurrency=concurrency,
        few_shot_examples=few_shot_examples,
        react_agent=react_agent,
    )
    return StreamingResponse(stream_iter, media_type="text/event-stream")


def prepare_and_stream_clarification(
    db: Session,
    *,
    owner_id: uuid.UUID,
    query_id: str,
    payload: ClarifyRequest,
    llm_client: LLMClient,
    mysql_runner: MySQLQueryRunner,
    storage: ObjectStorage,
    concurrency: QueryConcurrencyManager,
) -> StreamingResponse:
    settings = get_settings()
    tid = parse_uuid(query_id, ErrorCode.NOT_FOUND, "查询轮次不存在。")
    turn = db.scalar(
        select(QueryTurn).where(QueryTurn.id == tid, QueryTurn.owner_id == owner_id)
    )
    if turn is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轮次不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if turn.status != "WAITING_CLARIFICATION":
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前查询未处于待澄清状态。",
            status_code=status.HTTP_409_CONFLICT,
        )

    cid = parse_uuid(payload.clarification_id, ErrorCode.NOT_FOUND, "澄清记录不存在。")
    clar = db.scalar(
        select(QueryClarification).where(
            QueryClarification.id == cid,
            QueryClarification.turn_id == turn.id,
        )
    )
    if clar is None or clar.status != "PENDING":
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="澄清请求不存在或已处理。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    sess = _get_owned_session(db, owner_id, str(turn.session_id))
    dataset = get_owned_dataset(db, owner_id, str(turn.dataset_id))

    selection = dict(payload.selection or {})
    if not selection:
        for opt in clar.options_json or []:
            if (
                payload.answer.strip() in (str(opt.get("value") or ""), str(opt.get("label") or ""))
                and isinstance(opt.get("payload"), dict)
            ):
                selection = dict(opt["payload"])
                break

    if selection.get("cancel"):
        now = datetime.now(timezone.utc)
        clar.status = "CANCELLED"
        clar.answer_text = payload.answer
        clar.answered_at = now
        turn.status = "CANCELLED"
        db.commit()

        def _cancelled() -> Iterator[str]:
            yield _format_sse(
                "cancelled",
                {"turn_id": str(turn.id), "status": "CANCELLED"},
            )

        return StreamingResponse(_cancelled(), media_type="text/event-stream")

    max_attempt_no = max(
        db.scalars(select(QueryAttempt.attempt_no).where(QueryAttempt.turn_id == turn.id)).all(),
        default=1,
    )
    max_plan_no = max(
        db.scalars(
            select(QueryPlanVersion.version_no).where(QueryPlanVersion.turn_id == turn.id)
        ).all(),
        default=0,
    )

    attempt = QueryAttempt(
        turn_id=turn.id,
        session_id=sess.id,
        owner_id=owner_id,
        attempt_no=max_attempt_no + 1,
        status="RUNNING",
    )
    db.add(attempt)
    db.flush()

    concurrency.try_acquire(
        db,
        user_id=owner_id,
        session_id=sess.id,
        attempt_id=attempt.id,
        max_active_per_user=settings.max_active_query_per_user,
    )

    try:
        prev_plan: Optional[ResolvedQueryPlan] = None
        if turn.parent_turn_id:
            p_row = db.scalar(
                select(QueryPlanVersion)
                .where(QueryPlanVersion.turn_id == turn.parent_turn_id)
                .order_by(desc(QueryPlanVersion.version_no))
            )
            if p_row:
                prev_plan = ResolvedQueryPlan.model_validate(p_row.plan_json)

        clar.status = "ANSWERED"
        clar.answer_text = payload.answer.strip()
        clar.selection_json = selection
        clar.answered_at = datetime.now(timezone.utc)
        turn.status = "RUNNING"

        dialect = _dataset_dialect(db, dataset)
        outcome = resolve_query_plan(
            db,
            dataset=dataset,
            dialect=dialect,
            question=turn.question,
            previous_plan=prev_plan,
            clarification_answer=payload.answer.strip(),
            clarification_selection=selection,
        )
        plan_version: Optional[QueryPlanVersion] = None
        if outcome.plan is not None:
            outcome.plan.plan_version = max_plan_no + 1
            plan_version = QueryPlanVersion(
                turn_id=turn.id,
                version_no=outcome.plan.plan_version,
                plan_json=outcome.plan.model_dump(mode="json"),
                is_temporary_metric=outcome.plan.is_temporary_metric,
                schema_revision=dataset.schema_revision,
                semantic_revision=dataset.semantic_revision,
            )
            db.add(plan_version)

        react_agent = BoundedReActAgent(outcome.context)
        initial_strategy, initial_candidate, few_shot_examples = _prepare_initial_candidate(
            db=db,
            dataset=dataset,
            outcome=outcome,
            question=turn.question,
            llm_client=llm_client,
            react_agent=react_agent,
        )
        db.commit()
    except Exception:
        concurrency.release(user_id=owner_id, session_id=sess.id, attempt_id=attempt.id)
        db.rollback()
        raise

    stream_iter = _execute_plan_and_stream(
        db,
        owner_id=owner_id,
        sess=sess,
        dataset=dataset,
        turn=turn,
        attempt=attempt,
        plan_version=plan_version,
        outcome=outcome,
        initial_strategy=initial_strategy,
        initial_candidate=initial_candidate,
        llm_client=llm_client,
        mysql_runner=mysql_runner,
        storage=storage,
        concurrency=concurrency,
        few_shot_examples=few_shot_examples,
        react_agent=react_agent,
        is_clarify_resume=True,
    )
    return StreamingResponse(stream_iter, media_type="text/event-stream")


def cancel_query(
    db: Session,
    *,
    owner_id: uuid.UUID,
    query_id: str,
    concurrency: QueryConcurrencyManager,
) -> Dict[str, Any]:
    qid = parse_uuid(query_id, ErrorCode.NOT_FOUND, "查询记录不存在。")
    turn = db.scalar(select(QueryTurn).where(QueryTurn.id == qid, QueryTurn.owner_id == owner_id))
    attempt: Optional[QueryAttempt] = None
    if turn is None:
        attempt = db.scalar(
            select(QueryAttempt).where(QueryAttempt.id == qid, QueryAttempt.owner_id == owner_id)
        )
        if attempt is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                message="查询记录不存在。",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        turn = db.scalar(select(QueryTurn).where(QueryTurn.id == attempt.turn_id))
    assert turn is not None

    now = datetime.now(timezone.utc)
    concurrency.mark_cancelled(turn.id)
    if turn.status in {"CREATED", "RUNNING", "WAITING_CLARIFICATION"}:
        turn.status = "CANCELLED"

    attempts = db.scalars(
        select(QueryAttempt).where(
            QueryAttempt.turn_id == turn.id,
            QueryAttempt.status.in_(["CREATED", "RUNNING", "WAITING_CLARIFICATION"]),
        )
    ).all()
    for att in attempts:
        concurrency.mark_cancelled(att.id)
        att.status = "CANCELLED"
        att.cancelled_at = now
        att.ended_at = now
        concurrency.release(user_id=owner_id, session_id=turn.session_id, attempt_id=att.id)

    pending_clars = db.scalars(
        select(QueryClarification).where(
            QueryClarification.turn_id == turn.id,
            QueryClarification.status == "PENDING",
        )
    ).all()
    for c in pending_clars:
        c.status = "CANCELLED"

    db.commit()
    return {"turn_id": str(turn.id), "status": turn.status}


def _get_owned_result(db: Session, owner_id: uuid.UUID, result_id: str) -> QueryResult:
    rid = parse_uuid(result_id, ErrorCode.NOT_FOUND, "查询结果不存在。")
    res = db.scalar(
        select(QueryResult).where(QueryResult.id == rid, QueryResult.owner_id == owner_id)
    )
    if res is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询结果不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return res


def get_result_detail(db: Session, *, owner_id: uuid.UUID, result_id: str) -> Dict[str, Any]:
    res = _get_owned_result(db, owner_id, result_id)
    exec_row = db.scalar(select(QueryExecution).where(QueryExecution.id == res.execution_id))
    plan_row = db.scalar(
        select(QueryPlanVersion)
        .where(QueryPlanVersion.turn_id == res.turn_id)
        .order_by(desc(QueryPlanVersion.version_no))
    )
    return {
        "result_id": str(res.id),
        "execution_id": str(res.execution_id),
        "turn_id": str(res.turn_id),
        "session_id": str(res.session_id),
        "dataset_id": str(res.dataset_id),
        "row_count": res.row_count,
        "schema": res.schema_json,
        "preview_rows": res.preview_rows_json,
        "chart_recommendation": res.chart_recommendation_json,
        "sql_redacted": exec_row.sql_redacted if exec_row else "",
        "duration_ms": exec_row.duration_ms if exec_row else None,
        "plan_version": plan_row.version_no if plan_row else 1,
        "is_temporary_metric": plan_row.is_temporary_metric if plan_row else False,
        "created_at": res.created_at.isoformat(),
    }


def get_result_rows(
    db: Session,
    *,
    owner_id: uuid.UUID,
    result_id: str,
    offset: int,
    limit: int,
    storage: ObjectStorage,
) -> Dict[str, Any]:
    res = _get_owned_result(db, owner_id, result_id)
    if res.result_location:
        raw_bytes, _ = storage.get_object(res.result_location)
        payload = json.loads(raw_bytes.decode("utf-8"))
        all_rows = payload.get("rows", [])
    else:
        all_rows = list(res.preview_rows_json or [])

    sliced = all_rows[offset : offset + limit]
    return {
        "result_id": str(res.id),
        "total_rows": res.row_count,
        "offset": offset,
        "limit": limit,
        "rows": sliced,
    }


def get_result_sql(db: Session, *, owner_id: uuid.UUID, result_id: str) -> Dict[str, Any]:
    res = _get_owned_result(db, owner_id, result_id)
    exec_row = db.scalar(select(QueryExecution).where(QueryExecution.id == res.execution_id))
    return {
        "result_id": str(res.id),
        "execution_id": str(res.execution_id),
        "sql_redacted": exec_row.sql_redacted if exec_row else "",
        "duration_ms": exec_row.duration_ms if exec_row else None,
        "rows_returned": exec_row.rows_returned if exec_row else res.row_count,
        "read_only": True,
    }

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from itertools import chain
from typing import Any, Dict, Iterator, List, Optional

from fastapi import status
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.core.config import get_settings
from app.core.crypto import encrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.storage import ObjectStorage, StorageObjectNotFoundError, build_owner_object_key
from app.modules.datasets.models import Dataset
from app.modules.datasets.service import get_owned_dataset, parse_uuid
from app.modules.query.agents import (
    AnalysisAgent,
    ExecutionHarness,
    IntentPacket,
)
from app.modules.query.answers import answer, explain, result_answer, visible_answer
from app.modules.query.chat import service as chat
from app.modules.query.chat.evidence import calculation_summary, describe
from app.modules.query.chat.exploration import Exploration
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
from app.modules.query.models import (
    ExportJob,
    QueryAttempt,
    QueryClarification,
    QueryExecution,
    QueryPlanVersion,
    QueryResult,
    QuerySession,
    QueryTrace,
    QueryTurn,
)
from app.modules.query.planner.paths import include_bridges
from app.modules.query.planner.plan_patch import (
    apply_plan_patch,
    enrich_followup_value_filter,
)
from app.modules.query.planner.service import (
    PlanningOutcome,
    build_planner_context,
    resolve_query_plan,
    validate_question,
)
from app.modules.query.retrieval.hybrid_search import hybrid_retrieve
from app.modules.query.routing.recovery import StrategyName, decide_recovery
from app.modules.query.schemas import (
    ClarifyRequest,
    QueryStreamRequest,
    ResolvedQueryPlan,
    SessionCreateRequest,
    SQLCandidate,
)


def _format_sse(event_name: str, payload: Dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _answer_chunks(turn: QueryTurn) -> Iterator[str]:
    # Stream only the final display text, never the planner JSON or model reasoning.
    text = (turn.answer_json or {}).get("text") or ""
    for offset in range(0, len(text), 16):
        yield _format_sse("answer.delta", {"turn_id": str(turn.id), "text": text[offset:offset+16]})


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
        res_trace = db.scalar(
            select(QueryTrace)
            .where(QueryTrace.turn_id == turn.id, QueryTrace.owner_id == owner_id)
            .order_by(QueryTrace.created_at.desc())
        )
        turn_items.append(
            {
                "id": str(turn.id),
                "question": turn.question,
                "answer": visible_answer(turn, dataset),
                "parent_turn_id": str(turn.parent_turn_id) if turn.parent_turn_id else None,
                "status": turn.status,
                "created_at": turn.created_at.isoformat(),
                "plan_version": latest_plan.version_no if latest_plan else None,
                "is_temporary_metric": latest_plan.is_temporary_metric if latest_plan else False,
                "plan_summary": latest_plan.plan_json if latest_plan else None,
                "diagnosis_tree": res_trace.diagnosis_tree_json if res_trace else None,
                "sandbox_summary": res_trace.sandbox_summary_json if res_trace else None,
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
    db.query(QueryTurn).filter_by(session_id=sess.id, owner_id=owner_id).update({"answer_json": None})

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


def _record_llm_strategy_usage(
    harness: Optional[ExecutionHarness], llm_client: LLMClient, strategy: StrategyName
) -> None:
    if harness is None or strategy == "S0":
        return
    if hasattr(llm_client, "pop_last_usage"):
        usage = llm_client.pop_last_usage()
        if isinstance(usage, dict):
            harness.record_model_usage(usage)
            return
    harness.record_model_usage(
        {
            "tier": "strong",
            "model": harness.model_tier_usage["strong"]["model"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "duration_ms": 0,
        }
    )


def _persist_query_trace(
    db: Session,
    *,
    harness: Optional[ExecutionHarness],
    intent: Optional[IntentPacket],
    routed_agent: str,
    attempt: QueryAttempt,
    turn: QueryTurn,
    owner_id: uuid.UUID,
    dataset_id: uuid.UUID,
) -> Optional[Dict[str, Any]]:
    if harness is None:
        return None
    trace_row = QueryTrace(
        id=uuid.uuid4(),
        attempt_id=attempt.id,
        turn_id=turn.id,
        owner_id=owner_id,
        dataset_id=dataset_id,
        intent_json=intent.model_dump(mode="json") if intent is not None else {},
        routed_agent=routed_agent,
        model_tier_usage_json=harness.model_tier_usage,
        retrieved_evidence_json=harness.retrieved_evidence,
        node_statuses_json=harness.node_statuses,
        diagnosis_tree_json=harness.diagnosis_tree,
        sandbox_summary_json=harness.sandbox_summary,
        total_duration_ms=harness.total_duration_ms(),
    )
    db.add(trace_row)
    db.flush()
    return {
        "trace_id": str(trace_row.id),
        "turn_id": str(turn.id),
        "attempt_id": str(attempt.id),
        "routed_agent": routed_agent,
        "intent": trace_row.intent_json,
        "model_tier_usage": trace_row.model_tier_usage_json,
        "retrieved_evidence": trace_row.retrieved_evidence_json,
        "node_statuses": trace_row.node_statuses_json,
        "diagnosis_tree": trace_row.diagnosis_tree_json,
        "sandbox_summary": trace_row.sandbox_summary_json,
        "total_duration_ms": trace_row.total_duration_ms,
    }


def _iter_diagnosis_nodes(node: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    yield {k: v for k, v in node.items() if k != "children"}
    for child in node.get("children") or []:
        yield from _iter_diagnosis_nodes(child)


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
    harness: Optional[ExecutionHarness] = None,
    intent: Optional[IntentPacket] = None,
    routed_agent: str = "QueryAgent",
    attribution_metric: Optional[Dict[str, Any]] = None,
    is_clarify_resume: bool = False,
    live_updates: bool = False,
    decision: Optional[chat.Decision] = None,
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
                "stage": "核对指标与分组" if not is_clarify_resume else "应用补充条件",
                "progress": 20,
            },
        )
        if intent is not None:
            yield _format_sse(
                "intent.resolved",
                {
                    "turn_id": str(turn.id),
                    "attempt_id": str(attempt.id),
                    "intent": intent.model_dump(mode="json"),
                },
            )
            yield _format_sse(
                "agent.routed",
                {
                    "turn_id": str(turn.id),
                    "attempt_id": str(attempt.id),
                    "routed_agent": routed_agent,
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
            if harness is not None:
                harness.set_node("plan", "WAITING_CLARIFICATION", outcome.clarification.clarification_type)
            trace_summary = _persist_query_trace(
                db,
                harness=harness,
                intent=intent,
                routed_agent=routed_agent,
                attempt=attempt,
                turn=turn,
                owner_id=owner_id,
                dataset_id=dataset.id,
            )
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
            if trace_summary is not None:
                yield _format_sse("trace.summary", trace_summary)
            return

        assert outcome.plan is not None and plan_version is not None
        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "确认统计范围",
                "progress": 40,
            },
        )

        # Branch A: Attribution Diagnosis Tree via AnalysisAgent (P7-04 / AC-65)
        if attribution_metric is not None and intent is not None:
            yield _format_sse(
                "stage",
                {
                    "turn_id": str(turn.id),
                    "attempt_id": str(attempt.id),
                    "stage": "比较两期数据并拆解变化",
                    "progress": 70,
                },
            )
            try:
                attr_out = AnalysisAgent.run_attribution(
                    db,
                    context=outcome.context,
                    metric=attribution_metric,
                    filters=outcome.plan.filters,
                    attempt_id=attempt.id,
                    plan_version_id=plan_version.id,
                    question=turn.question,
                    intent=intent,
                    mysql_runner=mysql_runner,
                    harness=harness or ExecutionHarness(settings),
                )
                diag_tree = attr_out["diagnosis_tree"]
                for node_item in _iter_diagnosis_nodes(diag_tree["root"]):
                    yield _format_sse(
                        "attribution.node",
                        {
                            "turn_id": str(turn.id),
                            "attempt_id": str(attempt.id),
                            "node": node_item,
                        },
                    )
                processed = process_execution_result(
                    attr_out["columns"],
                    attr_out["rows"],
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
                res_row = QueryResult(
                    id=result_id,
                    execution_id=uuid.UUID(attr_out["execution_id"]),
                    owner_id=owner_id,
                    dataset_id=dataset.id,
                    session_id=sess.id,
                    turn_id=turn.id,
                    result_location=result_location,
                    schema_json=processed["schema"],
                    preview_rows_json=processed["preview_rows"],
                    chart_recommendation_json=processed["chart_recommendation"],
                    row_count=processed["row_count"],
                    source_dataset_version_id=None,
                    is_full_snapshot=True,
                    expires_at=now + timedelta(days=7),
                )
                turn.status = "SUCCEEDED"
                attempt.status = "SUCCEEDED"
                attempt.ended_at = now
                db.add(res_row)
                turn.answer_json = answer(
                    dataset, "analysis", diag_tree["summary"], operation="attribution",
                    comparison=[diag_tree["base_period"], diag_tree["curr_period"]],
                )
                trace_summary = _persist_query_trace(
                    db,
                    harness=harness,
                    intent=intent,
                    routed_agent=routed_agent,
                    attempt=attempt,
                    turn=turn,
                    owner_id=owner_id,
                    dataset_id=dataset.id,
                )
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
                if live_updates:
                    yield from _answer_chunks(turn)
                yield _format_sse(
                    "result",
                    {
                        "turn_id": str(turn.id),
                        "attempt_id": str(attempt.id),
                        "execution_id": attr_out["execution_id"],
                        "result_id": str(res_row.id),
                        "status": "SUCCEEDED",
                        "row_count": res_row.row_count,
                        "schema": res_row.schema_json,
                        "preview_rows": res_row.preview_rows_json,
                        "chart_recommendation": res_row.chart_recommendation_json,
                        "sql_redacted": attr_out["sql_redacted"],
                        "duration_ms": harness.total_duration_ms() if harness else 0,
                        "plan_version": plan_version.version_no,
                        "is_temporary_metric": plan_version.is_temporary_metric,
                        "basis": [*outcome.basis, f"波动归因结论: {diag_tree['summary']}"],
                        "answer": turn.answer_json,
                        "diagnosis_tree": diag_tree,
                    },
                )
                if trace_summary is not None:
                    yield _format_sse("trace.summary", trace_summary)
                return
            except AppError as exc:
                now = datetime.now(timezone.utc)
                if harness is not None:
                    harness.set_node("attribution", "FAILED", exc.code)
                turn.status = "FAILED"
                attempt.status = "FAILED"
                attempt.ended_at = now
                attempt.error_code = exc.code
                attempt.error_message = exc.message
                trace_summary = _persist_query_trace(
                    db,
                    harness=harness,
                    intent=intent,
                    routed_agent=routed_agent,
                    attempt=attempt,
                    turn=turn,
                    owner_id=owner_id,
                    dataset_id=dataset.id,
                )
                db.commit()
                yield _format_sse(
                    "error",
                    {
                        "turn_id": str(turn.id),
                        "attempt_id": str(attempt.id),
                        "status": "FAILED",
                        "error_code": exc.code,
                        "message": exc.message,
                    },
                )
                if trace_summary is not None:
                    yield _format_sse("trace.summary", trace_summary)
                return

        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "准备只读查询",
                "progress": 60,
            },
        )

        candidate = initial_candidate
        current_strategy: StrategyName = initial_strategy
        max_repairs = settings.max_sql_repairs
        last_error_code = ErrorCode.SQL_GENERATION_FAILED
        last_error_message = "SQL 生成或执行失败。"
        last_sql = candidate.sql if candidate else ""
        probed = set()

        yield _format_sse(
            "stage",
            {
                "turn_id": str(turn.id),
                "attempt_id": str(attempt.id),
                "stage": "校验并执行查询",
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
                    candidate = S1DirectGenerator(llm_client).generate(
                        question=turn.question,
                        plan=outcome.plan,
                        context=outcome.context,
                        few_shot_examples=active_few_shot,
                        evidence_notes=active_react.model_evidence(),
                        prior_questions=decision._prior_questions if decision else (),
                        previous_error=last_error_message,
                        previous_sql=last_sql,
                    )
                    _record_llm_strategy_usage(harness, llm_client, current_strategy)
                except AppError as exc:
                    last_error_code = exc.code
                    last_error_message = exc.message
                    if harness is not None:
                        harness.set_node("sql_guard", "FAILED", exc.code)
                    break

            if harness:
                harness.retrieved_evidence["repair_round"] = repair_round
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
                    model_query=current_strategy != "S0",
                    expected_shape=decision.expected_shape if decision else None,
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

                if (current_strategy != "S0" and decision and decision.expected_shape == "scalar"
                        and len(exec_out.rows) > 1):
                    raise AppError(code=ErrorCode.SQL_GENERATION_FAILED,
                                   message="要求单个统计值，返回了多行，请核对分组。", status_code=422)
                final_columns = exec_out.columns
                final_rows = exec_out.rows
                sandbox_summary: Optional[Dict[str, Any]] = None
                sandbox_chart_override: Optional[Dict[str, Any]] = None

                if (
                    routed_agent == "AnalysisAgent"
                    and intent is not None
                    and intent.intent_type == "deep_analysis"
                    and exec_out.rows
                ):
                    if len(exec_out.rows) >= guard_res.applied_limit:
                        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                                       message="结果已达到查询上限，无法确认统计范围完整。请缩小范围后重试。")
                    if live_updates:
                        label = {"pareto": "计算分组占比和集中度", "quantile": "计算中位数和分位数",
                                 "correlation": "计算相关系数"}.get(decision.statistic if decision else None, "计算专项统计")
                        yield _format_sse("stage", {"turn_id": str(turn.id), "attempt_id": str(attempt.id),
                                                    "stage": label, "progress": 88})
                    sandbox_out = AnalysisAgent.run_deep_analysis(
                        question=turn.question,
                        statistic=decision.statistic if decision else None,
                        columns=exec_out.columns,
                        rows=exec_out.rows,
                        harness=harness or ExecutionHarness(settings),
                    )
                    final_columns = list(sandbox_out.get("columns") or exec_out.columns)
                    final_rows = list(sandbox_out.get("rows") or exec_out.rows)
                    sandbox_chart_override = sandbox_out.get("chart_recommendation")
                    sandbox_summary = harness.sandbox_summary if harness else None
                    if sandbox_summary:
                        outcome.basis.append(f"二次统计分析: {sandbox_summary['summary']}")
                        yield _format_sse(
                            "sandbox.completed",
                            {
                                "turn_id": str(turn.id),
                                "attempt_id": str(attempt.id),
                                "sandbox_summary": sandbox_summary,
                            },
                        )

                processed = process_execution_result(
                    final_columns,
                    final_rows,
                    preview_limit=settings.result_initial_rows,
                )
                if sandbox_chart_override:
                    processed["chart_recommendation"] = sandbox_chart_override

                analyze = False
                if sandbox_summary:
                    result_text = answer(dataset, "analysis", sandbox_summary["summary"], operation=sandbox_summary["analysis_kind"])
                elif outcome.plan.calculation and current_strategy == "S0":
                    result_text = answer(
                        dataset, "calculation",
                        calculation_summary(outcome.plan, processed["all_rows"], turn.question),
                        dimensions=[d.alias for d in outcome.plan.dimensions], additive=[],
                        limited=processed["row_count"] >= guard_res.applied_limit,
                    )
                else:
                    explore = bool(intent and intent.intent_type == "insight" and current_strategy == "S0")
                    analyze = explore or bool(decision and decision.needs_analysis and not outcome.plan.calculation)
                    exploration = None
                    if analyze:
                        yield _format_sse("stage", {"turn_id": str(turn.id), "attempt_id": str(attempt.id),
                                                    "stage": "核对数据并分析结果", "progress": 90})
                    if explore:
                        exploration = Exploration(
                            outcome, db=db, attempt_id=attempt.id, mysql_runner=mysql_runner,
                            version_id=exec_out.version_id, harness=harness,
                            cancelled=lambda: _is_attempt_cancelled(
                                db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id),
                        )
                    result_text = result_answer(
                        dataset, outcome, processed, guard_res.applied_limit, current_strategy == "S0",
                        insight=analyze, exploration=exploration,
                        question=turn.question, client=llm_client, harness=harness,
                    )
                if not sandbox_summary and analyze and _is_attempt_cancelled(
                    db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id
                ):
                    execution_rec.status = "CANCELLED"
                    _mark_cancelled_records(db, turn, attempt)
                    yield _format_sse("cancelled", {
                        "turn_id": str(turn.id), "attempt_id": str(attempt.id), "status": "CANCELLED",
                    })
                    return

                if not sandbox_summary:
                    result_text["evidence"] = describe(
                        outcome, compiled=current_strategy=="S0", processed=processed, limit=guard_res.applied_limit,
                        source_table_ids=guard_res.source_table_ids, relation_ids=guard_res.relation_ids,
                        repairs=repair_round, evidence=harness.retrieved_evidence if harness else {},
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
                turn.answer_json = result_text
                if harness is not None:
                    harness.set_node("sql_guard", "SUCCEEDED", "guard_validated")
                    harness.set_node("execution", "SUCCEEDED", f"rows={res_row.row_count}")
                    if sandbox_summary is None:
                        harness.set_node("synthesis", "SUCCEEDED", "grounded_summary")
                trace_summary = _persist_query_trace(
                    db,
                    harness=harness,
                    intent=intent,
                    routed_agent=routed_agent,
                    attempt=attempt,
                    turn=turn,
                    owner_id=owner_id,
                    dataset_id=dataset.id,
                )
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
                result_payload: Dict[str, Any] = {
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
                    "answer": turn.answer_json,
                }
                if sandbox_summary is not None:
                    result_payload["sandbox_summary"] = sandbox_summary
                if live_updates:
                    yield from _answer_chunks(turn)
                yield _format_sse("result", result_payload)
                if trace_summary is not None:
                    yield _format_sse("trace.summary", trace_summary)
                return

            except AppError as exc:
                execution_rec.status = "FAILED"
                execution_rec.error_code = exc.code
                execution_rec.error_message = exc.message
                if harness is not None:
                    if exc.code in {ErrorCode.SQL_NOT_ALLOWED, ErrorCode.FORBIDDEN}:
                        harness.set_node("sql_guard", "FAILED", exc.code)
                    else:
                        harness.set_node("sql_guard", "SUCCEEDED", "guard_validated")
                        harness.set_node("execution", "FAILED", exc.code)
                db.commit()
                last_error_code = exc.code
                last_error_message = exc.message
                candidate = None

                recovery = decide_recovery(
                    exc,
                    current_strategy=current_strategy,
                    repair_round=repair_round,
                    max_repairs=max_repairs,
                    react_batches_used=active_react.trace.batches_used,
                    max_react_batches=active_react.max_batches,
                )
                if not recovery.should_retry:
                    break
                yield _format_sse("stage", {"turn_id":str(turn.id),"attempt_id":str(attempt.id),
                                            "stage":"正在核对字段与统计口径","progress":82})

                if recovery.trigger_react and outcome.plan.base_table_id in outcome.context.tables_by_id:
                    try:
                        details = exc.details or {}
                        source_id = details.get("evidence_table") or next(
                            (tid for tid, t in outcome.context.tables_by_id.items()
                             if t.physical_name.casefold() in last_sql.casefold()), outcome.plan.base_table_id)
                        tool = details.get("evidence_tool", "get_table_schema")
                        requests = [(tool, "table", source_id)]
                        if tool == "get_relation_info":
                            requests.append(("get_table_schema", "table", source_id))
                        requests.extend(("get_metric_definition", "metric", m.metric_id)
                                        for m in outcome.plan.metric_refs[:2])
                        pending = [req for req in requests if req not in probed][:active_react.max_calls_per_batch]
                        if pending:
                            active_react.collect_evidence_batch(
                                [{"tool": kind, key: ref} for kind, key, ref in pending],
                                db=db, attempt_id=attempt.id, mysql_runner=mysql_runner,
                            )
                            probed.update(pending)
                            harness.retrieved_evidence["repair_batches"] = active_react.trace.batches_used
                    except AppError:
                        pass
                current_strategy = recovery.next_strategy

        now = datetime.now(timezone.utc)
        turn.status = "FAILED"
        attempt.status = "FAILED"
        attempt.ended_at = now
        attempt.error_code = last_error_code
        attempt.error_message = last_error_message
        trace_summary = _persist_query_trace(
            db,
            harness=harness,
            intent=intent,
            routed_agent=routed_agent,
            attempt=attempt,
            turn=turn,
            owner_id=owner_id,
            dataset_id=dataset.id,
        )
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
        if trace_summary is not None:
            yield _format_sse("trace.summary", trace_summary)
    finally:
        concurrency.release(user_id=owner_id, session_id=sess.id, attempt_id=attempt.id)


def _prune_llm_context_payload(
    outcome: PlanningOutcome,
    selected_table_ids: List[str],
) -> tuple[List[str], int, float]:
    """Prune only LLM-facing schema payload while keeping full sql_guard allowlists intact."""
    all_table_ids = set(outcome.context.tables_by_id.keys())
    total_tables = len(all_table_ids)
    keep_ids = {str(tid) for tid in selected_table_ids if str(tid) in all_table_ids}
    if not keep_ids:
        return list(all_table_ids), total_tables, 0.0

    if outcome.plan is not None:
        if outcome.plan.base_table_id in all_table_ids:
            keep_ids.add(outcome.plan.base_table_id)
        for mr in outcome.plan.metric_refs:
            m = outcome.context.metrics_by_id.get(mr.metric_id) or outcome.context.temporary_metrics.get(
                mr.metric_id
            )
            if m and str(m.get("table_id") or "") in all_table_ids:
                keep_ids.add(str(m["table_id"]))
        for dim in outcome.plan.dimensions:
            fld = outcome.context.allowed_fields_by_id.get(dim.field_id)
            if fld and str(fld.get("table_id") or "") in all_table_ids:
                keep_ids.add(str(fld["table_id"]))
        for flt in outcome.plan.filters:
            fld = outcome.context.allowed_fields_by_id.get(flt.field_id)
            if fld and str(fld.get("table_id") or "") in all_table_ids:
                keep_ids.add(str(fld["table_id"]))
        if outcome.plan.time_range:
            fld = outcome.context.allowed_fields_by_id.get(outcome.plan.time_range.field_id)
            if fld and str(fld.get("table_id") or "") in all_table_ids:
                keep_ids.add(str(fld["table_id"]))
        for rel_id in outcome.plan.join_relation_ids:
            rel = outcome.context.relations_by_id.get(rel_id)
            if not rel:
                continue
            lt = str(rel.get("left_table_id") or "")
            rt = str(rel.get("right_table_id") or "")
            if lt in all_table_ids:
                keep_ids.add(lt)
            if rt in all_table_ids:
                keep_ids.add(rt)

    keep_ids = include_bridges(keep_ids, outcome.context.relations_by_id) & all_table_ids
    effective_count = len(keep_ids)
    effective_ratio = (
        round(max(0.0, (total_tables - effective_count) / total_tables), 4)
        if total_tables > 0
        else 0.0
    )
    if effective_ratio > 0.0:
        payload = outcome.context.llm_context_payload
        payload["tables"] = [
            t for t in (payload.get("tables") or []) if str(t.get("id") or "") in keep_ids
        ]
        payload["metrics"] = [
            m for m in (payload.get("metrics") or []) if str(m.get("table_id") or "") in keep_ids
        ]
        payload["table_rules"] = [
            r for r in (payload.get("table_rules") or []) if str(r.get("table_id") or "") in keep_ids
        ]
        payload["relations"] = [
            r
            for r in (payload.get("relations") or [])
            if str(r.get("left_table_id") or "") in keep_ids
            and str(r.get("right_table_id") or "") in keep_ids
        ]
    ordered_keep = [tid for tid in selected_table_ids if tid in keep_ids] + sorted(
        keep_ids - set(selected_table_ids)
    )
    return ordered_keep, effective_count, effective_ratio


def _retrieve_for_model(db, owner_id, dataset, turn, dialect, outcome, harness):
    if harness.retrieved_evidence.get("scope_table_ids"):
        return
    evidence = hybrid_retrieve(
        db, owner_id=owner_id, dataset_id=dataset.id, question=turn.question, dialect=dialect,
    )
    tables = list(evidence["selected_table_ids"])
    harness.example_scores = {
        str(ex["id"]): float(ex.get("rrf_score") or 0) for ex in evidence["few_shot_examples"]
    }
    count = evidence["selected_tables_count"]
    ratio = evidence["schema_compression_ratio"]
    if ratio > 0 and tables:
        # Keep explicitly referenced tables even when retrieval scores favor similar names.
        for tid, table in outcome.context.tables_by_id.items():
            if tid not in tables and any(name and name.casefold() in turn.question.casefold()
                                         for name in (table.display_name, table.logical_name)):
                tables.append(tid)
        for mid in evidence["matched_metric_ids"]:
            metric = outcome.context.metrics_by_id.get(str(mid))
            if metric and str(metric["table_id"]) not in tables:
                tables.append(str(metric["table_id"]))
        tables, count, ratio = _prune_llm_context_payload(outcome, tables)
    harness.retrieved_evidence = {
        key: evidence[key] for key in ("total_tables", "matched_metric_ids", "matched_term_ids",
                                       "matched_rule_ids", "embedding_degraded")
    }
    harness.retrieved_evidence.update(
        selected_table_ids=tables, selected_tables_count=count, schema_compression_ratio=ratio,
        few_shot_ids=[ex["id"] for ex in evidence["few_shot_examples"]],
    )
    harness.set_node("retrieval", "SUCCEEDED", f"compression={ratio}")


def _prepare_initial_candidate(
    *,
    db: Session,
    owner_id: uuid.UUID,
    dataset: Dataset,
    outcome: PlanningOutcome,
    question: str,
    llm_client: LLMClient,
    react_agent: BoundedReActAgent,
    harness: Optional[ExecutionHarness] = None,
    skip_initial_sql: bool = False,
    allow_s0_for_sandbox: bool = False,
    decision: Optional[chat.Decision] = None,
) -> tuple[StrategyName, Optional[SQLCandidate], List[Dict[str, Any]]]:
    if skip_initial_sql or outcome.clarification is not None or outcome.plan is None:
        if skip_initial_sql and harness is not None:
            harness.set_node("plan", "SUCCEEDED", "attribution_planned")
        return "S0", None, []
    effective_freeform = False if allow_s0_for_sandbox else outcome.needs_freeform_s1
    s0_ok = S0Compiler.supports(
        outcome.plan, outcome.context, needs_freeform_s1=effective_freeform
    )
    if outcome.plan.calculation and not s0_ok:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="当前关联可能重复计算，无法安全汇总。请确认指标和表关系。")
    if decision and decision.action == "query" and not decision.tool and decision.sql.strip():
        if harness:
            harness.set_node("plan", "SUCCEEDED", "query")
        return "S1", SQLCandidate(
            sql=decision.sql.strip(), params=decision.params, strategy="S1",
            plan_version=outcome.plan.plan_version, dialect=outcome.context.dialect,
        ), []
    if allow_s0_for_sandbox and not s0_ok:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="无法确定统计口径，请指定已启用的指标和分组字段。")
    strategy: StrategyName = "S0" if s0_ok else "S1"
    if harness is not None:
        harness.set_node(
            "plan",
            "SUCCEEDED",
            "deterministic_compiled" if strategy == "S0" else "model_synthesized",
        )
    if strategy == "S0":
        return "S0", S0Compiler.compile_sql(outcome.plan, outcome.context), []

    few_shot_examples = [] if harness and harness.retrieved_evidence.get("scope_table_ids") else retrieve_few_shot_examples(
        db,
        cached_scores=harness.example_scores if harness else None,
        dataset_id=dataset.id,
        dialect=outcome.context.dialect,
        question=question,
        plan=outcome.plan,
        owner_id=owner_id,
    )
    cand = S1DirectGenerator(llm_client).generate(
        question=question,
        plan=outcome.plan,
        context=outcome.context,
        few_shot_examples=few_shot_examples,
        evidence_notes=react_agent.model_evidence(),
    )
    _record_llm_strategy_usage(harness, llm_client, strategy)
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
        saved = visible_answer(existing_turn, dataset)
        if saved and res_row is None:
            prior_attempt = db.scalar(select(QueryAttempt.id).where(
                QueryAttempt.turn_id == existing_turn.id, QueryAttempt.owner_id == owner_id,
                QueryAttempt.status == "SUCCEEDED",
            ))
            return StreamingResponse(iter([_format_sse("answer", {
                "attempt_id": str(prior_attempt),
                "turn_id": str(existing_turn.id), "answer": saved, "status": "SUCCEEDED",
            })]), media_type="text/event-stream")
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
                        "answer": saved,
                    },
                )

            return StreamingResponse(_replay(), media_type="text/event-stream")

    # Determine previous turn's plan for multi-turn follow-up inheritance (AC-20)
    prev_plan: Optional[ResolvedQueryPlan] = None
    prev_turn = db.scalar(
        select(QueryTurn)
        .where(QueryTurn.session_id == sess.id, QueryTurn.status == "SUCCEEDED",
               QueryTurn.owner_id == owner_id,
               select(QueryPlanVersion.id).where(QueryPlanVersion.turn_id == QueryTurn.id).exists())
        .order_by(desc(QueryTurn.created_at))
    )
    if prev_turn is not None:
        last = db.scalar(select(QueryTrace.retrieved_evidence_json).where(
            QueryTrace.turn_id == prev_turn.id, QueryTrace.owner_id == owner_id
        ).order_by(desc(QueryTrace.created_at))) or {}
        if set(last.get("scope_table_ids", [])) != set(payload.table_ids):
            prev_turn = None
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
        created_at=datetime.now(timezone.utc),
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

    common = {"turn_id": str(turn.id), "attempt_id": str(attempt.id)}
    session_id, attempt_id = sess.id, attempt.id

    def prepare() -> Iterator[str]:
        nonlocal prev_turn, prev_plan
        try:
            dialect = _dataset_dialect(db, dataset)
            harness = ExecutionHarness(settings)
            intent: Optional[IntentPacket] = None
            routed_agent = "QueryAgent"

            decision = None
            if payload.table_ids:
                harness.retrieved_evidence["scope_table_ids"] = payload.table_ids
                harness.retrieved_evidence["selected_table_ids"] = payload.table_ids
                harness.retrieved_evidence["selected_tables_count"] = len(set(payload.table_ids))
            if payload.plan_patch is not None:
                if prev_plan is None:
                    raise AppError(
                        code=ErrorCode.VALIDATION_ERROR,
                        message="当前会话尚未产生可修订的分析计划，请先发起首轮问数。",
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    )
                ctx = build_planner_context(db, dataset, dialect, payload.table_ids)
                intent = IntentPacket(intent_type="data_query")
                routed_agent = chat.specialist(intent)
                harness.set_node("intent", "SUCCEEDED", f"patch:{intent.intent_type}")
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
                ctx = build_planner_context(db, dataset, dialect, payload.table_ids)
                validate_question(ctx, turn.question)
                if prev_plan and (
                    prev_plan.schema_revision != dataset.schema_revision
                    or prev_plan.semantic_revision != dataset.semantic_revision
                ):
                    prev_plan = prev_turn = None
                previous = visible_answer(prev_turn, dataset) if prev_turn else None
                if previous and previous.get("kind") != "stale" and prev_turn and prev_plan:
                    # Keep the two most recent linked requests, without result rows or SQL.
                    questions = [prev_turn.question]
                    if prev_turn.parent_turn_id:
                        parent = db.scalar(select(QueryTurn).where(
                            QueryTurn.id == prev_turn.parent_turn_id, QueryTurn.owner_id == owner_id,
                            QueryTurn.session_id == sess.id, QueryTurn.dataset_id == dataset.id,
                            QueryTurn.status == "SUCCEEDED",
                        ))
                        if parent and (visible_answer(parent, dataset) or {}).get("kind") not in {None, "stale"}:
                            questions.insert(0, parent.question)
                    previous = {**previous, "questions": questions}
                react_agent = BoundedReActAgent(ctx)
                if payload.analysis_mode == "auto" and (len(ctx.tables_by_id) > 5 or len(ctx.allowed_fields_by_id) > 100):
                    _retrieve_for_model(db, owner_id, dataset, turn, dialect,
                                        PlanningOutcome(plan=prev_plan, context=ctx), harness)
                harness.retrieved_evidence.setdefault("total_tables", len(ctx.tables_by_id))
                service = chat.ChatService(ctx, llm_client, harness, react_agent)
                if payload.analysis_mode == "auto":
                    if payload.live_updates:
                        yield _format_sse("stage", {**common, "stage": "理解问题并选择分析方式", "progress": 12})
                    intent, prev_plan, insight_field_id = service.decide(
                        turn.question, previous, prev_plan, payload.base_plan_version,
                        db=db, attempt_id=attempt.id, mysql_runner=mysql_runner,
                    )
                    decision = service.decision
                else:
                    decision = chat.Decision(
                        action="query",
                        tool="attribution" if payload.analysis_mode == "attribution" else "statistics",
                        statistic=None if payload.analysis_mode == "attribution" else payload.analysis_mode,
                    )
                    intent, prev_plan, insight_field_id = decision.trace(), None, None
                    harness.retrieved_evidence["analysis_mode"] = payload.analysis_mode
                if payload.live_updates and _is_attempt_cancelled(
                    db, concurrency=concurrency, turn_id=turn.id, attempt_id=attempt.id
                ):
                    _mark_cancelled_records(db, turn, attempt)
                    yield _format_sse("cancelled", {**common, "status": "CANCELLED"})
                    return
                if not prev_plan and intent.intent_type != "interpret":
                    turn.parent_turn_id = None
                if not decision or decision.action == "query":
                    outcome = resolve_query_plan(
                        db, dataset=dataset, dialect=dialect, question=turn.question,
                        previous_plan=prev_plan, context=ctx, insight_field_id=insight_field_id,
                        calculation=decision.calculation if decision else None,
                        analysis_metrics=intent.metric_hints if intent.intent_type == "attribution" or (
                            decision and decision.tool == "statistics" and decision.statistic != "correlation"
                        ) else (),
                        analysis_group=intent.group_by if intent.intent_type == "deep_analysis" else None,
                    )
                    # A failed routing call must not silently select the first table or
                    # answer a constrained question with an unfiltered dataset total.
                    if (intent.used_fallback and outcome.plan and not outcome.needs_freeform_s1 and not prev_plan
                            and (dataset.source_type == "MYSQL" or len(ctx.tables_by_id) > 1)):
                        plan = outcome.plan
                        mandatory = {str(f["field_id"]) for rule in ctx.rules for f in rule["filter_spec"]}
                        has_scope = (plan.dimensions or plan.time_range or plan.join_relation_ids
                                     or any(f.field_id not in mandatory for f in plan.filters))
                        exact_metric = any(
                            (ref.alias or "").casefold() == turn.question.strip().casefold()
                            for ref in plan.metric_refs
                        )
                        if not has_scope and not exact_metric:
                            decision = chat.Decision(
                                action="clarify", needs_tables=True,
                                text="暂时无法确认查询范围。请指定要统计的字段和筛选条件，或检查是否需要补充关联表。",
                            )
                            intent = decision.trace()
                if decision and decision.action != "query":
                    kind = intent.intent_type
                    if payload.live_updates:
                        label = {"interpret": "解读上次的查询结果", "clarify": "整理需要确认的条件",
                                 "explore": "检查数据质量"}.get(kind, "整理字段与业务定义")
                        yield _format_sse("stage", {**common, "stage": label, "progress": 80})
                    harness.set_node("intent", "SUCCEEDED", kind)
                    if decision and decision.text.strip() and kind in {"overview", "clarify"}:
                        turn.answer_json = answer(
                            dataset, kind, decision.text.strip(), suggestions=decision.suggestions,
                            needs_tables=kind == "clarify" and decision.needs_tables,
                            missing_concepts=[s[:64] for s in decision.missing_concepts] if decision.needs_tables else [],
                        )
                    else:
                        turn.answer_json = explain(db, ctx, kind, turn.question, prev_turn, llm_client, harness)
                    if payload.live_updates and concurrency.is_cancelled(turn.id, attempt.id):
                        db.rollback()
                        _mark_cancelled_records(db, turn, attempt)
                        yield _format_sse("cancelled", {**common, "status": "CANCELLED"})
                        return
                    turn.status = attempt.status = "SUCCEEDED"
                    attempt.ended_at = datetime.now(timezone.utc)
                    harness.set_node("synthesis", "SUCCEEDED", kind)
                    trace = _persist_query_trace(
                        db, harness=harness, intent=intent, routed_agent="AnalysisAgent",
                        attempt=attempt, turn=turn, owner_id=owner_id, dataset_id=dataset.id,
                    )
                    events = [
                        _format_sse("intent.resolved", {**common, "intent": intent.model_dump()}),
                        _format_sse("agent.routed", {**common, "routed_agent": "AnalysisAgent"}),
                        *(_answer_chunks(turn) if payload.live_updates else ()),
                        _format_sse("answer", {**common, "answer": turn.answer_json, "status": turn.status}),
                        _format_sse("trace.summary", trace),
                    ]
                    db.commit()
                    concurrency.release(user_id=owner_id, session_id=sess.id, attempt_id=attempt.id)
                    yield from events
                    return

                routed_agent = chat.specialist(intent)
                harness.set_node("intent", "SUCCEEDED", intent.intent_type)
                review = service.review_statistic(turn.question, outcome.plan)
                if review and review.action == "clarify":
                    raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422, message=review.text)
                if review:
                    decision, intent = review, review.trace()
                    routed_agent = chat.specialist(intent)
                    harness.set_node("intent", "SUCCEEDED", intent.intent_type)
                simple = outcome.plan and S0Compiler.supports(
                    outcome.plan, ctx, needs_freeform_s1=outcome.needs_freeform_s1,
                )
                if harness.example_scores is None:
                    if simple or outcome.clarification or (decision and decision.sql) or intent.intent_type in {"attribution", "deep_analysis"}:
                        harness.set_node("retrieval", "SKIPPED", "bound_context")
                    else:
                        _retrieve_for_model(db, owner_id, dataset, turn, dialect, outcome, harness)

                if not insight_field_id and outcome.plan and not outcome.plan.calculation and outcome.clarification is None:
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

            attribution_metric: Optional[Dict[str, Any]] = None
            allow_s0_for_sandbox = False
            if (
                routed_agent == "AnalysisAgent"
                and intent is not None
                and intent.intent_type == "attribution"
                and outcome.clarification is None
            ):
                if outcome.plan and len(outcome.plan.metric_refs) == 1:
                    attribution_metric = outcome.context.metrics_by_id.get(outcome.plan.metric_refs[0].metric_id)
                if not attribution_metric and outcome.plan and not outcome.plan.metric_refs:
                    attribution_metric = AnalysisAgent.find_attribution_metric(turn.question, intent, outcome.context)
                if outcome.plan and outcome.plan.time_range:
                    raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                                   message="请明确列出要比较的两个周期，例如 2025-03 相比 2025-02。")
                if not attribution_metric:
                    raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                                   message="请明确指定一个已启用的归因指标。")
            elif (
                routed_agent == "AnalysisAgent"
                and intent is not None
                and intent.intent_type == "deep_analysis"
                and outcome.plan is not None
            ):
                if decision and decision.statistic in {"pareto", "quantile"} and (
                    len(outcome.plan.metric_refs) != 1 or len(outcome.plan.dimensions) != 1
                ):
                    raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                                   message="请指定一个分组字段和一个已启用的指标，例如按地区统计销售额。")
                allow_s0_for_sandbox = True
                outcome.plan.limit = min(settings.result_cache_max_rows, settings.sandbox_max_rows, 10000)

            initial_strategy, initial_candidate, few_shot_examples = _prepare_initial_candidate(
                db=db,
                owner_id=owner_id,
                dataset=dataset,
                outcome=outcome,
                question=turn.question,
                llm_client=llm_client,
                react_agent=react_agent,
                harness=harness,
                skip_initial_sql=attribution_metric is not None,
                allow_s0_for_sandbox=allow_s0_for_sandbox, decision=decision,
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
            harness=harness,
            intent=intent,
            routed_agent=routed_agent,
            attribution_metric=attribution_metric, decision=decision, live_updates=payload.live_updates,
        )
        yield from stream_iter

    if not payload.live_updates:
        # Preserve HTTP validation failures for clients using the original event contract.
        events = prepare()
        return StreamingResponse(chain([next(events)], events), media_type="text/event-stream")

    # Make this turn cancellable while retrieval and model selection are still running.
    try:
        db.commit()
    except Exception:
        concurrency.release(user_id=owner_id, session_id=session_id, attempt_id=attempt_id)
        raise

    def cleanup():
        # A disconnected client can stop consuming before the execution iterator starts.
        concurrency.release(user_id=owner_id, session_id=session_id, attempt_id=attempt_id)
        db.rollback()
        db.refresh(attempt)
        if attempt.status == "RUNNING":
            _mark_cancelled_records(db, turn, attempt)

    def live() -> Iterator[str]:
        try:
            yield _format_sse("stage", {**common, "stage": "核对可用数据和字段", "progress": 5})
            yield from prepare()
        except Exception as exc:
            db.rollback()
            db.refresh(attempt)
            if attempt.status == "CANCELLED":
                yield _format_sse("cancelled", {**common, "status": "CANCELLED"})
                return
            if attempt.status != "RUNNING":
                raise
            code = exc.code if isinstance(exc, AppError) else ErrorCode.SQL_GENERATION_FAILED
            message = exc.message if isinstance(exc, AppError) else "暂时无法完成分析，请重试。"
            attempt.status = turn.status = "FAILED"
            attempt.ended_at = datetime.now(timezone.utc)
            attempt.error_code, attempt.error_message = code, message
            db.commit()
            yield _format_sse("error", {**common, "error_code": code, "message": message})

    return StreamingResponse(
        live(), media_type="text/event-stream", background=BackgroundTask(cleanup),
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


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
        evidence = db.scalar(select(QueryTrace.retrieved_evidence_json).where(
            QueryTrace.attempt_id == clar.attempt_id, QueryTrace.owner_id == owner_id
        )) or {}
        scope_ids = evidence.get("scope_table_ids", [])
        outcome = resolve_query_plan(
            db,
            context=build_planner_context(db, dataset, dialect, scope_ids),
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
        harness = ExecutionHarness(settings)
        if scope_ids:
            harness.retrieved_evidence["scope_table_ids"] = scope_ids
        intent = IntentPacket(intent_type="data_query")
        harness.set_node("intent", "SUCCEEDED", intent.intent_type)
        routed_agent = chat.specialist(intent)
        initial_strategy, initial_candidate, few_shot_examples = _prepare_initial_candidate(
            db=db,
            owner_id=owner_id,
            dataset=dataset,
            outcome=outcome,
            question=turn.question,
            llm_client=llm_client,
            react_agent=react_agent,
            harness=harness,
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
        harness=harness,
        intent=intent,
        routed_agent=routed_agent,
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


def get_turn_trace(db: Session, *, owner_id: uuid.UUID, turn_id: str) -> Dict[str, Any]:
    """Return owner-scoped observability trace for a query turn (D-14 / AC-60)."""
    tid = parse_uuid(turn_id, ErrorCode.NOT_FOUND, "查询轨迹不存在。")
    turn = db.scalar(
        select(QueryTurn).where(QueryTurn.id == tid, QueryTurn.owner_id == owner_id)
    )
    if turn is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轨迹不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    trace = db.scalar(
        select(QueryTrace)
        .where(QueryTrace.turn_id == turn.id, QueryTrace.owner_id == owner_id)
        .order_by(QueryTrace.created_at.desc())
    )
    if trace is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轨迹不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    latest_exec = db.scalar(
        select(QueryExecution)
        .where(QueryExecution.attempt_id == trace.attempt_id)
        .order_by(QueryExecution.repair_round.desc())
    )
    return {
        "id": str(trace.id),
        "turn_id": str(trace.turn_id),
        "attempt_id": str(trace.attempt_id),
        "dataset_id": str(trace.dataset_id),
        "routed_agent": trace.routed_agent,
        "sql_strategy": latest_exec.strategy if latest_exec else None,
        "intent": trace.intent_json,
        "model_tier_usage": trace.model_tier_usage_json,
        "retrieved_evidence": trace.retrieved_evidence_json,
        "node_statuses": trace.node_statuses_json,
        "diagnosis_tree": trace.diagnosis_tree_json,
        "sandbox_summary": trace.sandbox_summary_json,
        "total_duration_ms": trace.total_duration_ms,
        "created_at": trace.created_at.isoformat(),
    }

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import status
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import encrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.storage import ObjectStorage, build_owner_object_key
from app.modules.analysis.models import SavedAnalysis
from app.modules.analysis.schemas import (
    RerunAnalysisRequest,
    SaveAnalysisRequest,
    UpdateAnalysisRequest,
)
from app.modules.datasets.models import Dataset
from app.modules.datasets.service import parse_uuid
from app.modules.query.execution.executor import MySQLQueryRunner, execute_readonly_sql
from app.modules.query.execution.result_processor import (
    process_execution_result,
    redact_sql_for_display,
)
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s0_compiler import S0Compiler
from app.modules.query.generators.s1_direct import LLMClient, S1DirectGenerator
from app.modules.query.models import (
    QueryAttempt,
    QueryExecution,
    QueryPlanVersion,
    QueryResult,
    QuerySession,
    QueryTurn,
)
from app.modules.query.planner.plan_patch import apply_plan_patch
from app.modules.query.planner.service import PlannerContext, build_planner_context
from app.modules.query.schemas import (
    DimensionRef,
    FilterCondition,
    OrderBySpec,
    PlanPatch,
    ResolvedQueryPlan,
    TimeRangeSpec,
)


def _snapshot_from_result(res: QueryResult, sql_redacted: str = "") -> Dict[str, Any]:
    return {
        "result_id": str(res.id),
        "row_count": res.row_count,
        "schema": res.schema_json,
        "preview_rows": res.preview_rows_json,
        "chart_recommendation": res.chart_recommendation_json,
        "sql_redacted": sql_redacted,
        "captured_at": res.created_at.isoformat() if res.created_at else datetime.now(timezone.utc).isoformat(),
    }


def _dependency_snapshot(plan: ResolvedQueryPlan, dataset: Dataset) -> Dict[str, Any]:
    field_ids = sorted(
        {
            *(d.field_id for d in plan.dimensions),
            *(f.field_id for f in plan.filters),
            *([plan.time_range.field_id] if plan.time_range else []),
        }
    )
    return {
        "schema_revision": dataset.schema_revision,
        "semantic_revision": dataset.semantic_revision,
        "base_table_id": plan.base_table_id,
        "metric_ids": [m.metric_id for m in plan.metric_refs],
        "field_ids": field_ids,
        "relation_ids": list(plan.join_relation_ids),
    }


def _serialize_analysis(
    row: SavedAnalysis,
    *,
    dataset_name: Optional[str] = None,
    duplicate_name_warning: bool = False,
) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "dataset_id": str(row.dataset_id) if row.dataset_id else None,
        "dataset_name": dataset_name,
        "name": row.title,
        "description": row.description,
        "plan_json": row.plan_json,
        "dependency_snapshot": row.dependency_snapshot_json,
        "latest_result_id": str(row.latest_result_id) if row.latest_result_id else None,
        "latest_snapshot": row.latest_snapshot_json,
        "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
        "last_run_status": row.last_run_status,
        "last_run_error_code": row.last_run_error_code,
        "last_run_error_message": row.last_run_error_message,
        "status": row.status,
        "duplicate_name_warning": duplicate_name_warning,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _get_owned_analysis(db: Session, owner_id: uuid.UUID, analysis_id: str) -> SavedAnalysis:
    aid = parse_uuid(analysis_id, ErrorCode.NOT_FOUND, "保存的分析资产不存在。")
    row = db.scalar(
        select(SavedAnalysis).where(
            SavedAnalysis.id == aid,
            SavedAnalysis.owner_id == owner_id,
            SavedAnalysis.status != "DELETED",
            SavedAnalysis.deleted_at.is_(None),
        )
    )
    if row is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="保存的分析资产不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return row


def _validate_plan_dependencies(context: PlannerContext, plan: ResolvedQueryPlan) -> None:
    if plan.base_table_id not in context.tables_by_id:
        raise AppError(
            code=ErrorCode.SCHEMA_CHANGED,
            message="保存分析所依赖的数据表已不存在或失效，请修复配置后重试。",
            status_code=status.HTTP_409_CONFLICT,
        )
    forbidden_ids = {str(f["id"]) for f in context.forbidden_fields}

    for mr in plan.metric_refs:
        if not plan.is_temporary_metric and mr.metric_id not in context.metrics_by_id:
            raise AppError(
                code=ErrorCode.SCHEMA_CHANGED,
                message=f"分析依赖的指标（{mr.alias}）已变更或尚未生效，请检查指标配置。",
                status_code=status.HTTP_409_CONFLICT,
            )

    referenced_field_ids = [
        *(d.field_id for d in plan.dimensions),
        *(f.field_id for f in plan.filters),
        *([plan.time_range.field_id] if plan.time_range else []),
    ]
    for fid in referenced_field_ids:
        if fid in forbidden_ids:
            raise AppError(
                code=ErrorCode.SCHEMA_CHANGED,
                message="分析依赖的字段已被数据治理策略设为禁查，无法按原口径重跑。",
                status_code=status.HTTP_409_CONFLICT,
            )
        if fid not in context.allowed_fields_by_id:
            raise AppError(
                code=ErrorCode.SCHEMA_CHANGED,
                message="分析依赖的字段已变更或不存在，请修复配置后重试。",
                status_code=status.HTTP_409_CONFLICT,
            )

    for rel_id in plan.join_relation_ids:
        if rel_id not in context.relations_by_id:
            raise AppError(
                code=ErrorCode.SCHEMA_CHANGED,
                message="分析依赖的表关联关系已失效或需重新验证。",
                status_code=status.HTTP_409_CONFLICT,
            )


def _apply_temporary_overrides(
    base_plan: ResolvedQueryPlan,
    overrides: Optional[Dict[str, Any]],
    context: PlannerContext,
) -> ResolvedQueryPlan:
    if not overrides:
        return base_plan.model_copy(deep=True)

    if isinstance(overrides.get("operations"), list):
        patch = PlanPatch(
            base_plan_version=base_plan.plan_version,
            operations=overrides["operations"],
        )
        patched, _ = apply_plan_patch(
            base_plan=base_plan,
            patch=patch,
            context=context,
            latest_version=base_plan.plan_version,
        )
        return patched

    plan = base_plan.model_copy(deep=True)
    forbidden_ids = {str(f["id"]) for f in context.forbidden_fields}

    if "time_range" in overrides and overrides["time_range"] is not None:
        tr_raw = overrides["time_range"]
        if isinstance(tr_raw, str):
            tf_id = plan.time_range.field_id if plan.time_range else ""
            if not tf_id:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="当前分析未绑定时间字段，临时覆盖 time_range 需提供 field_id。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            plan.time_range = TimeRangeSpec(
                field_id=tf_id,
                expression=tr_raw,
                timezone=context.dataset.timezone or "Asia/Shanghai",
            )
        elif isinstance(tr_raw, dict):
            tf_id = str(
                tr_raw.get("field_id") or (plan.time_range.field_id if plan.time_range else "")
            )
            if tf_id in forbidden_ids:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message="禁止使用受限字段作为临时时间口径。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            if tf_id not in context.allowed_fields_by_id:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="临时时间字段不存在或未授权。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            plan.time_range = TimeRangeSpec(
                field_id=tf_id,
                expression=str(tr_raw.get("expression") or "last_30_days"),
                timezone=str(tr_raw.get("timezone") or context.dataset.timezone or "Asia/Shanghai"),
            )

    if "filters" in overrides and isinstance(overrides["filters"], list):
        new_filters: List[FilterCondition] = []
        for item in overrides["filters"]:
            flt = FilterCondition.model_validate(item)
            if flt.field_id in forbidden_ids:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message="禁止使用受限字段作为临时筛选条件。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            if flt.field_id not in context.allowed_fields_by_id:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="临时筛选字段不存在或未授权。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            new_filters.append(flt)
        plan.filters = new_filters

    if "dimensions" in overrides and isinstance(overrides["dimensions"], list):
        new_dims: List[DimensionRef] = []
        for item in overrides["dimensions"]:
            fid = str(item["field_id"]) if isinstance(item, dict) else str(item)
            if fid in forbidden_ids:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message="禁止将受限字段添加为临时维度。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            if fid not in context.allowed_fields_by_id:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="临时维度字段不存在或未授权。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            fld = context.allowed_fields_by_id[fid]
            alias = (
                str(item["alias"])
                if isinstance(item, dict) and item.get("alias")
                else str(fld.get("display_name") or fld.get("physical_name"))
            )
            new_dims.append(DimensionRef(field_id=fid, alias=alias))
        plan.dimensions = new_dims

    if "order_by" in overrides and isinstance(overrides["order_by"], list):
        plan.order_by = [OrderBySpec.model_validate(o) for o in overrides["order_by"]]

    if "limit" in overrides and overrides["limit"] is not None:
        plan.limit = max(1, min(int(overrides["limit"]), 2000))

    plan.plan_version = base_plan.plan_version + 1
    return plan


def create_saved_analysis(
    db: Session,
    *,
    owner_id: uuid.UUID,
    payload: SaveAnalysisRequest,
) -> Dict[str, Any]:
    rid = parse_uuid(payload.query_result_id, ErrorCode.NOT_FOUND, "源查询结果不存在。")
    res = db.scalar(select(QueryResult).where(QueryResult.id == rid, QueryResult.owner_id == owner_id))
    if res is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="源查询结果不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    dataset = db.scalar(
        select(Dataset).where(
            Dataset.id == res.dataset_id,
            Dataset.owner_id == owner_id,
            Dataset.status != "DELETED",
            Dataset.deleted_at.is_(None),
        )
    )
    if dataset is None:
        raise AppError(
            code=ErrorCode.DATASET_NOT_FOUND,
            message="关联数据集不存在或已删除，无法保存分析。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    plan = ResolvedQueryPlan.model_validate(payload.plan_json)
    clean_title = payload.name.strip()

    # Check duplicate names without blocking or overwriting (P-07 / AC-53)
    dup_count = int(
        db.scalar(
            select(func.count(SavedAnalysis.id)).where(
                SavedAnalysis.owner_id == owner_id,
                SavedAnalysis.status != "DELETED",
                SavedAnalysis.deleted_at.is_(None),
                SavedAnalysis.title == clean_title,
            )
        )
        or 0
    )

    exec_row = db.scalar(select(QueryExecution).where(QueryExecution.id == res.execution_id))
    now = datetime.now(timezone.utc)
    analysis = SavedAnalysis(
        id=uuid.uuid4(),
        owner_id=owner_id,
        dataset_id=dataset.id,
        title=clean_title,
        description=(payload.description or "").strip(),
        plan_json=plan.model_dump(mode="json"),
        dependency_snapshot_json=_dependency_snapshot(plan, dataset),
        latest_result_id=res.id,
        latest_snapshot_json=_snapshot_from_result(
            res, sql_redacted=exec_row.sql_redacted if exec_row else ""
        ),
        last_success_at=res.created_at or now,
        last_run_status="SUCCEEDED",
        status="ACTIVE",
    )
    db.add(analysis)
    db.commit()
    db.refresh(analysis)
    return _serialize_analysis(
        analysis,
        dataset_name=dataset.name,
        duplicate_name_warning=dup_count > 0,
    )


def list_saved_analyses(db: Session, *, owner_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = db.execute(
        select(SavedAnalysis, Dataset.name)
        .outerjoin(Dataset, SavedAnalysis.dataset_id == Dataset.id)
        .where(
            SavedAnalysis.owner_id == owner_id,
            SavedAnalysis.status != "DELETED",
            SavedAnalysis.deleted_at.is_(None),
        )
        .order_by(desc(SavedAnalysis.updated_at))
    ).all()
    return [_serialize_analysis(row, dataset_name=ds_name) for row, ds_name in rows]


def get_saved_analysis(db: Session, *, owner_id: uuid.UUID, analysis_id: str) -> Dict[str, Any]:
    row = _get_owned_analysis(db, owner_id, analysis_id)
    ds_name = None
    if row.dataset_id:
        ds = db.scalar(select(Dataset).where(Dataset.id == row.dataset_id))
        ds_name = ds.name if ds else None
    return _serialize_analysis(row, dataset_name=ds_name)


def update_saved_analysis(
    db: Session,
    *,
    owner_id: uuid.UUID,
    analysis_id: str,
    payload: UpdateAnalysisRequest,
) -> Dict[str, Any]:
    row = _get_owned_analysis(db, owner_id, analysis_id)
    dup_warning = False
    if payload.name is not None:
        clean_title = payload.name.strip()
        dup_count = int(
            db.scalar(
                select(func.count(SavedAnalysis.id)).where(
                    SavedAnalysis.owner_id == owner_id,
                    SavedAnalysis.id != row.id,
                    SavedAnalysis.status != "DELETED",
                    SavedAnalysis.deleted_at.is_(None),
                    SavedAnalysis.title == clean_title,
                )
            )
            or 0
        )
        dup_warning = dup_count > 0
        row.title = clean_title
    if payload.description is not None:
        row.description = payload.description.strip()
    db.commit()
    db.refresh(row)
    ds_name = None
    if row.dataset_id:
        ds = db.scalar(select(Dataset).where(Dataset.id == row.dataset_id))
        ds_name = ds.name if ds else None
    return _serialize_analysis(row, dataset_name=ds_name, duplicate_name_warning=dup_warning)


def delete_saved_analysis(
    db: Session,
    *,
    owner_id: uuid.UUID,
    analysis_id: str,
) -> Dict[str, Any]:
    row = _get_owned_analysis(db, owner_id, analysis_id)
    row.status = "DELETED"
    row.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"deleted": True, "analysis_id": str(row.id)}


def run_saved_analysis(
    db: Session,
    *,
    owner_id: uuid.UUID,
    analysis_id: str,
    payload: RerunAnalysisRequest,
    llm_client: LLMClient,
    mysql_runner: MySQLQueryRunner,
    storage: ObjectStorage,
) -> Dict[str, Any]:
    row = _get_owned_analysis(db, owner_id, analysis_id)
    if row.status == "DATASET_DELETED" or row.dataset_id is None:
        raise AppError(
            code=ErrorCode.DATASET_NOT_FOUND,
            message="该分析所关联的数据集已删除，无法重新运行。",
            status_code=status.HTTP_409_CONFLICT,
            details={"preserved_snapshot": row.latest_snapshot_json},
        )

    dataset = db.scalar(
        select(Dataset).where(
            Dataset.id == row.dataset_id,
            Dataset.owner_id == owner_id,
            Dataset.status != "DELETED",
            Dataset.deleted_at.is_(None),
        )
    )
    if dataset is None:
        raise AppError(
            code=ErrorCode.DATASET_NOT_FOUND,
            message="关联数据集不存在或已删除，无法重新运行。",
            status_code=status.HTTP_409_CONFLICT,
            details={"preserved_snapshot": row.latest_snapshot_json},
        )
    if dataset.status != "AVAILABLE":
        raise AppError(
            code=ErrorCode.SCHEMA_CHANGED,
            message=f"关联数据集当前状态为 {dataset.status}，请先修复或同步后再运行。",
            status_code=status.HTTP_409_CONFLICT,
            details={"preserved_snapshot": row.latest_snapshot_json},
        )

    settings = get_settings()
    dialect = "mysql" if dataset.source_type == "MYSQL" else db.get_bind().dialect.name
    context = build_planner_context(db, dataset, dialect)
    base_plan = ResolvedQueryPlan.model_validate(row.plan_json)

    try:
        _validate_plan_dependencies(context, base_plan)
    except AppError as exc:
        if payload.mode == "original":
            row.last_run_status = "FAILED"
            row.last_run_error_code = exc.code
            row.last_run_error_message = exc.message
            row.status = "NEEDS_REPAIR"
            db.commit()
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            details={
                "preserved_snapshot": row.latest_snapshot_json,
                "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
            },
        ) from exc

    target_plan = (
        _apply_temporary_overrides(base_plan, payload.overrides, context)
        if payload.mode == "temporary"
        else base_plan
    )

    # Ensure an execution session exists for FK traceability without altering user conversations
    sess_id = None
    if row.latest_result_id:
        prev_res = db.scalar(select(QueryResult).where(QueryResult.id == row.latest_result_id))
        if prev_res:
            sess_id = prev_res.session_id
    if sess_id is None:
        sys_sess = QuerySession(
            owner_id=owner_id,
            dataset_id=dataset.id,
            title=f"[分析重跑] {row.title}"[:200],
        )
        db.add(sys_sess)
        db.flush()
        sess_id = sys_sess.id

    turn = QueryTurn(
        session_id=sess_id,
        owner_id=owner_id,
        dataset_id=dataset.id,
        question=f"[{payload.mode}] {row.title}",
        status="RUNNING",
    )
    db.add(turn)
    db.flush()

    attempt = QueryAttempt(
        turn_id=turn.id,
        session_id=sess_id,
        owner_id=owner_id,
        attempt_no=1,
        status="RUNNING",
    )
    db.add(attempt)
    db.flush()

    plan_ver = QueryPlanVersion(
        turn_id=turn.id,
        version_no=target_plan.plan_version,
        plan_json=target_plan.model_dump(mode="json"),
        is_temporary_metric=target_plan.is_temporary_metric,
        schema_revision=dataset.schema_revision,
        semantic_revision=dataset.semantic_revision,
    )
    db.add(plan_ver)
    db.flush()

    try:
        if S0Compiler.supports(target_plan, context):
            strategy = "S0"
            candidate = S0Compiler.compile_sql(target_plan, context)
        else:
            strategy = "S1"
            candidate = S1DirectGenerator(llm_client).generate(
                question=row.title, plan=target_plan, context=context
            )

        cipher_params = encrypt_secret(
            json.dumps(candidate.params, ensure_ascii=False, default=str)
        )
        exec_rec = QueryExecution(
            attempt_id=attempt.id,
            plan_version_id=plan_ver.id,
            repair_round=0,
            strategy=strategy,
            sql_redacted=redact_sql_for_display(candidate.sql),
            bind_params_ciphertext=cipher_params,
            status="RUNNING",
        )
        db.add(exec_rec)
        db.flush()

        guarded = validate_sql_candidate(
            candidate.sql,
            candidate.params,
            context,
            max_rows_limit=settings.result_cache_max_rows,
        )
        exec_rec.sql_redacted = redact_sql_for_display(guarded.safe_sql)
        exec_out = execute_readonly_sql(
            db,
            context=context,
            attempt_id=attempt.id,
            safe_sql=guarded.safe_sql,
            params=guarded.params,
            mysql_runner=mysql_runner,
        )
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
        exec_rec.status = "SUCCEEDED"
        exec_rec.duration_ms = exec_out.duration_ms
        exec_rec.rows_returned = processed["row_count"]
        turn.status = "SUCCEEDED"
        attempt.status = "SUCCEEDED"
        attempt.ended_at = now

        res_row = QueryResult(
            id=result_id,
            execution_id=exec_rec.id,
            owner_id=owner_id,
            dataset_id=dataset.id,
            session_id=sess_id,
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
        db.add(res_row)
        db.flush()

        result_payload = {
            "result_id": str(res_row.id),
            "row_count": res_row.row_count,
            "schema": res_row.schema_json,
            "preview_rows": res_row.preview_rows_json,
            "chart_recommendation": res_row.chart_recommendation_json,
            "sql_redacted": exec_rec.sql_redacted,
            "duration_ms": exec_out.duration_ms,
            "executed_at": now.isoformat(),
        }

        if payload.mode == "original":
            # Atomic snapshot update ONLY on original rerun success (D-08 / AC-30)
            row.latest_result_id = res_row.id
            row.latest_snapshot_json = _snapshot_from_result(res_row, sql_redacted=exec_rec.sql_redacted)
            row.last_success_at = now
            row.last_run_status = "SUCCEEDED"
            row.last_run_error_code = None
            row.last_run_error_message = None
            row.status = "ACTIVE"
            row.dependency_snapshot_json = _dependency_snapshot(target_plan, dataset)

        db.commit()
        return {
            "analysis_id": str(row.id),
            "mode": payload.mode,
            "run_status": "SUCCEEDED",
            "definition_updated": False,
            "snapshot_updated": payload.mode == "original",
            "temporary_plan": target_plan.model_dump(mode="json") if payload.mode == "temporary" else None,
            "result": result_payload,
        }
    except AppError as exc:
        now = datetime.now(timezone.utc)
        turn.status = "FAILED"
        attempt.status = "FAILED"
        attempt.ended_at = now
        attempt.error_code = exc.code
        attempt.error_message = exc.message
        if payload.mode == "original":
            # Preserve prior snapshot & last_success_at on failure (AC-31)
            row.last_run_status = "FAILED"
            row.last_run_error_code = exc.code
            row.last_run_error_message = exc.message
        db.commit()
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            details={
                "preserved_snapshot": row.latest_snapshot_json,
                "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
            },
        ) from exc


def save_as_saved_analysis(
    db: Session,
    *,
    owner_id: uuid.UUID,
    source_analysis_id: str,
    payload: SaveAnalysisRequest,
) -> Dict[str, Any]:
    _get_owned_analysis(db, owner_id, source_analysis_id)
    return create_saved_analysis(db, owner_id=owner_id, payload=payload)

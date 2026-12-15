from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from fastapi import status
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.query.planner.service import (
    PlannerContext,
    _find_join_relations,
)

if TYPE_CHECKING:
    from app.modules.query.evidence.react_tools import BoundedReActAgent
    from app.modules.query.execution.executor import MySQLQueryRunner
from app.modules.query.schemas import (
    DimensionRef,
    FilterCondition,
    MetricRef,
    OrderBySpec,
    PlanPatch,
    ResolvedQueryPlan,
    TimeRangeSpec,
)

_VALUE_ONLY_FILTER_RE = re.compile(
    r"(?:只看|仅看|筛选)\s*['\"]?([^\s，,。；;'\"]+)['\"]?",
    re.IGNORECASE,
)


def _ensure_field_allowed(field_id: str, context: PlannerContext) -> Dict[str, Any]:
    for ff in context.forbidden_fields:
        if str(ff["id"]) == field_id or str(ff["physical_name"]).lower() == field_id.lower():
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message=f"字段「{ff['display_name']}」已被数据治理策略禁止查询，请求已拦截。",
                status_code=status.HTTP_403_FORBIDDEN,
            )
    fld = context.allowed_fields_by_id.get(field_id)
    if fld is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"引用的字段「{field_id}」不存在或未获查询授权。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return fld


def _resolve_filter_target_id(op_target: Optional[str], op_value: Any) -> Optional[str]:
    if op_target:
        cleaned = op_target.strip()
        if cleaned.startswith("filter_"):
            return cleaned[7:]
        return cleaned
    if isinstance(op_value, dict) and op_value.get("field_id"):
        return str(op_value["field_id"]).strip()
    return None


def apply_plan_patch(
    *,
    base_plan: ResolvedQueryPlan,
    patch: PlanPatch,
    context: PlannerContext,
    latest_version: int,
) -> Tuple[ResolvedQueryPlan, List[str]]:
    """Apply restricted SDD §5.4 PlanPatch operations with optimistic version lock."""
    if patch.base_plan_version != latest_version:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=(
                f"上下文版本冲突（请求版本 v{patch.base_plan_version}，"
                f"当前最新为 v{latest_version}），请基于最新轮次重新发起。"
            ),
            status_code=status.HTTP_409_CONFLICT,
        )

    plan = base_plan.model_copy(deep=True)
    if plan.calculation and any(op.op not in {"add_filter", "remove_filter", "replace_filter",
                                            "replace_time_range", "replace_limit"} for op in patch.operations):
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="调整计算维度或指标时，请直接提出新的分析问题。")
    basis: List[str] = ["基于结构化 PlanPatch 更新指定分析条件"]

    for op_item in patch.operations:
        op = op_item.op
        target_id = op_item.target_id
        val = op_item.value

        if op == "reset_plan":
            plan.filters = []
            plan.dimensions = []
            plan.time_range = None
            plan.order_by = []
            basis.append("重置筛选、维度与时间条件")
            continue

        if op in {"add_filter", "replace_filter"}:
            if not isinstance(val, dict):
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="过滤操作需要结构化条件对象。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            fid = str(val.get("field_id") or target_id or "").strip()
            fld = _ensure_field_allowed(fid, context)
            flt = FilterCondition(
                field_id=str(fld["id"]),
                op=val.get("op", "eq"),
                value=val.get("value"),
            )
            if op == "replace_filter":
                plan.filters = [f for f in plan.filters if f.field_id != str(fld["id"])]
            plan.filters.append(flt)
            basis.append(f"更新筛选: {fld['display_name']} {flt.op} {flt.value}")
            continue

        if op == "remove_filter":
            fid = _resolve_filter_target_id(target_id, val)
            if not fid:
                plan.filters = []
            else:
                plan.filters = [f for f in plan.filters if f.field_id != fid]
            basis.append("移除指定筛选条件")
            continue

        if op == "replace_time_range":
            if not isinstance(val, dict) or not val.get("expression"):
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="replace_time_range 需要提供 expression。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            tf_id = str(
                val.get("field_id")
                or target_id
                or (plan.time_range.field_id if plan.time_range else "")
            ).strip()
            if not tf_id:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="未指定时间字段 ID。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            tf = _ensure_field_allowed(tf_id, context)
            plan.time_range = TimeRangeSpec(
                field_id=str(tf["id"]),
                expression=str(val["expression"]),
                timezone=str(val.get("timezone") or context.dataset.timezone or "Asia/Shanghai"),
            )
            basis.append(f"更新时间范围: {tf['display_name']} ({plan.time_range.expression})")
            continue

        if op == "add_dimension":
            fid = str(
                (val.get("field_id") if isinstance(val, dict) else val) or target_id or ""
            ).strip()
            fld = _ensure_field_allowed(fid, context)
            if all(d.field_id != str(fld["id"]) for d in plan.dimensions):
                alias = (
                    str(val["alias"])
                    if isinstance(val, dict) and val.get("alias")
                    else str(fld.get("display_name") or fld.get("physical_name"))
                )
                plan.dimensions.append(DimensionRef(field_id=str(fld["id"]), alias=alias))
            basis.append(f"新增维度: {fld['display_name']}")
            continue

        if op == "remove_dimension":
            fid = str(
                (val.get("field_id") if isinstance(val, dict) else val) or target_id or ""
            ).strip()
            plan.dimensions = [d for d in plan.dimensions if d.field_id != fid]
            basis.append("移除指定维度")
            continue

        if op == "replace_metric":
            mid = str(
                (val.get("metric_id") if isinstance(val, dict) else val) or target_id or ""
            ).strip()
            metric = context.metrics_by_id.get(mid)
            if metric is None:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="目标指标不存在或未通过审核启用。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            alias = (
                str(val["alias"])
                if isinstance(val, dict) and val.get("alias")
                else str(metric["name"])
            )
            plan.metric_refs = [MetricRef(metric_id=mid, alias=alias)]
            plan.base_table_id = str(metric["table_id"])
            basis.append(f"切换指标: {metric['name']}")
            continue

        if op == "replace_sort":
            raw_orders = val if isinstance(val, list) else [val]
            parsed_orders: List[OrderBySpec] = []
            for item in raw_orders:
                if isinstance(item, dict) and item.get("target"):
                    parsed_orders.append(
                        OrderBySpec(
                            target=str(item["target"]),
                            direction="asc" if item.get("direction") == "asc" else "desc",
                        )
                    )
            plan.order_by = parsed_orders
            basis.append("更新排序规则")
            continue

        if op == "replace_limit":
            raw_limit = val.get("limit") if isinstance(val, dict) else val
            try:
                lim = max(1, min(int(raw_limit), 2000))
            except (TypeError, ValueError) as exc:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="replace_limit 需要正整数。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                ) from exc
            plan.limit = lim
            basis.append(f"更新返回条数上限: {lim}")
            continue

    # Recompute approved joins across referenced tables
    referenced_tables = [plan.base_table_id]
    all_metrics = {**context.metrics_by_id, **context.temporary_metrics}
    for mr in plan.metric_refs:
        m = all_metrics.get(mr.metric_id)
        if m and m.get("table_id"):
            referenced_tables.append(str(m["table_id"]))
    for dim in plan.dimensions:
        f = context.allowed_fields_by_id.get(dim.field_id)
        if f:
            referenced_tables.append(str(f["table_id"]))
    for flt in plan.filters:
        f = context.allowed_fields_by_id.get(flt.field_id)
        if f:
            referenced_tables.append(str(f["table_id"]))
    if plan.time_range:
        f = context.allowed_fields_by_id.get(plan.time_range.field_id)
        if f:
            referenced_tables.append(str(f["table_id"]))

    plan.join_relation_ids = _find_join_relations(
        plan.base_table_id, referenced_tables, context.relations_by_id
    )
    plan.query_type = "aggregation" if (plan.metric_refs or plan.dimensions) else "detail"
    plan.plan_version = latest_version + 1
    plan.schema_revision = context.dataset.schema_revision
    plan.semantic_revision = context.dataset.semantic_revision
    return plan, basis


def enrich_followup_value_filter(
    *,
    question: str,
    previous_plan: Optional[ResolvedQueryPlan],
    resolved_plan: ResolvedQueryPlan,
    context: PlannerContext,
    basis: List[str],
    db: Session,
    attempt_id: uuid.UUID,
    mysql_runner: MySQLQueryRunner,
    react_agent: BoundedReActAgent,
) -> ResolvedQueryPlan:
    """Resolve value-only follow-ups like '只看华东' (AC-19) via bounded column profiling."""
    if previous_plan is None:
        return resolved_plan
    if len(resolved_plan.filters) > len(previous_plan.filters):
        return resolved_plan

    m = _VALUE_ONLY_FILTER_RE.search(question)
    if not m:
        return resolved_plan

    candidate_value = m.group(1).strip()
    if not candidate_value:
        return resolved_plan

    # Skip if the token is already one of the column display/physical names
    for f in context.allowed_fields_by_id.values():
        if candidate_value.lower() in {
            str(f.get("display_name") or "").lower(),
            str(f.get("physical_name") or "").lower(),
        }:
            return resolved_plan

    matched = react_agent.find_column_matching_value(
        candidate_value,
        base_table_id=resolved_plan.base_table_id,
        db=db,
        attempt_id=attempt_id,
        mysql_runner=mysql_runner,
    )
    if not matched:
        return resolved_plan

    fid = str(matched["field_id"])
    updated = resolved_plan.model_copy(deep=True)
    updated.filters = [f for f in updated.filters if f.field_id != fid] + [
        FilterCondition(field_id=fid, op="eq", value=candidate_value)
    ]
    basis.append(f"自动识别筛选值「{candidate_value}」-> 字段「{matched['display_name']}」")
    return updated

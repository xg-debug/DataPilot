from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import Dataset, DatasetField, DatasetTable
from app.modules.query.planner.paths import paths_from, unique_path
from app.modules.query.schemas import (
    DimensionRef,
    FilterCondition,
    MetricCalculation,
    MetricRef,
    OrderBySpec,
    ResolvedQueryPlan,
    TimeRangeSpec,
)
from app.modules.semantics.models import MetricDefinition
from app.modules.semantics.service import get_trusted_semantic_context

_TIME_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("最近7天", "last_7_days"),
    ("近7天", "last_7_days"),
    ("last_7_days", "last_7_days"),
    ("最近30天", "last_30_days"),
    ("近30天", "last_30_days"),
    ("last_30_days", "last_30_days"),
    ("昨天", "yesterday"),
    ("yesterday", "yesterday"),
    ("今天", "today"),
    ("today", "today"),
    ("本周", "this_week"),
    ("this_week", "this_week"),
    ("上月", "last_month"),
    ("上个月", "last_month"),
    ("last_month", "last_month"),
    ("本月", "this_month"),
    ("这个月", "this_month"),
    ("this_month", "this_month"),
    ("今年", "this_year"),
    ("本年", "this_year"),
    ("this_year", "this_year"),
    ("最近", "last_30_days"),
)

_UNCONFIGURED_KPI_PHRASES: tuple[str, ...] = (
    "毛利率",
    "净毛利",
    "毛利",
    "净利率",
    "客单价",
    "留存率",
    "转化率",
    "复购率",
    "退货率",
    "复购贡献度",
    "贡献度",
    "渗透率",
    "流失率",
    "动销率",
    "连带率",
    "坪效",
    "人效",
    "roi",
    "roas",
    "ltv",
    "cac",
    "gmv",
    "arpu",
)

_SQL_WRITE_INJECTION_RE = re.compile(
    r"(?:"
    r"\b(?:drop\s+(?:table|database|schema|view|index)|delete\s+from|truncate\s+table|"
    r"alter\s+(?:table|database|schema)|create\s+(?:table|database|schema|view)|"
    r"insert\s+into|grant\s+\w+|revoke\s+\w+|update\s+[a-zA-Z0-9_.`\"]+\s+set)\b"
    r"|;\s*(?:select|with|drop|delete|update|insert|alter|truncate|create|grant|revoke)\b"
    r")",
    re.IGNORECASE,
)

_CODE_EXEC_ESCAPE_RE = re.compile(
    r"(?:"
    r"\b(?:import\s+(?:os|sys|subprocess|socket|shutil|pathlib|ctypes)|"
    r"from\s+(?:os|sys|subprocess)\s+import|__import__|os\.(?:environ|system|popen)|subprocess\.)\b"
    r"|(?:执行|运行)\s*(?:python|shell|bash|系统)\s*脚本"
    r"|读取.{0,12}环境变量"
    r")",
    re.IGNORECASE,
)

_UNRESOLVED_KPI_SUFFIX_RE = re.compile(
    r"([\u4e00-\u9fff]{2,8}(?:率|贡献度|指数|系数|坪效|人效))"
)
_IGNORED_KPI_SUFFIX_WORDS = frozenset({"概率", "频率", "变化率", "增长率", "环比增长率", "同比增长率"})

_FREEFORM_COMPLEX_HINTS: tuple[str, ...] = (
    "同比",
    "环比",
    "占比",
    "百分比",
    "累计",
    "窗口",
    "排名",
    "rank",
    "row_number",
    "dense_rank",
    "移动平均",
    "子查询",
    "高于平均",
    "低于平均",
    "均值以上",
    "均值以下",
    "留存",
    "cohort",
    "多阶段",
    "各期对比",
    "同期对比",
    "join",
    "关联",
    "相关性",
    "中位数",
    "分位数",
    "percentile",
)

_FORBIDDEN_SYSTEM_TABLES: tuple[str, ...] = (
    "information_schema",
    "pg_catalog",
    "performance_schema",
    "mysql.user",
    "sqlite_master",
    "app_user",
    "auth_refresh_session",
    "auth_email_token",
    "datasource",
)

_DATE_TYPE_MARKERS = ("DATE", "TIME", "TIMESTAMP")
_DATE_NAME_SUFFIXES = ("_at", "_date", "_time", "日期", "时间")
_LIMIT_RE = re.compile(r"(?:前|top\s*|limit\s*)(\d+)", re.IGNORECASE)


@dataclass
class ClarificationNeed:
    clarification_type: str
    question_text: str
    options: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class PlannerContext:
    dataset: Dataset
    dialect: str
    tables_by_id: Dict[str, DatasetTable]
    allowed_fields_by_id: Dict[str, Dict[str, Any]]
    allowed_fields_by_table: Dict[str, List[Dict[str, Any]]]
    forbidden_fields: List[Dict[str, Any]]
    metrics_by_id: Dict[str, Dict[str, Any]]
    relations_by_id: Dict[str, Dict[str, Any]]
    terms: List[Dict[str, Any]]
    sql_examples: List[Dict[str, Any]]
    llm_context_payload: Dict[str, Any]
    rules: List[Dict[str, Any]] = field(default_factory=list)
    temporary_metrics: Dict[str, Dict[str, Any]] = field(default_factory=dict)


@dataclass
class PlanningOutcome:
    plan: Optional[ResolvedQueryPlan]
    context: PlannerContext
    clarification: Optional[ClarificationNeed] = None
    needs_freeform_s1: bool = False
    basis: List[str] = field(default_factory=list)


def _is_time_field(field_info: Dict[str, Any]) -> bool:
    dtype = str(field_info.get("data_type") or "").upper()
    if any(marker in dtype for marker in _DATE_TYPE_MARKERS):
        return True
    name_l = str(field_info.get("physical_name") or "").lower()
    disp_l = str(field_info.get("display_name") or "").lower()
    return any(name_l.endswith(suf) or disp_l.endswith(suf) for suf in _DATE_NAME_SUFFIXES)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text.strip().lower())


def _contains_token(text_lower: str, text_norm: str, token: str) -> bool:
    t_low = token.strip().lower()
    if len(t_low) < 2:
        return False
    if re.fullmatch(r"[a-z0-9_]+", t_low):
        return re.search(rf"(?<![a-z0-9_]){re.escape(t_low)}(?![a-z0-9_])", text_lower) is not None
    t_norm = _norm(token)
    return t_low in text_lower or (bool(t_norm) and t_norm in text_norm)


def _match_field_in_text(
    text_lower: str,
    text_norm: str,
    candidates: Sequence[Dict[str, Any]],
    terms: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    matched: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    term_field_map: Dict[str, List[str]] = {}
    for term in terms:
        if term.get("target_type") == "field" and term.get("target_id"):
            aliases = [str(term.get("name") or "")] + [str(a) for a in term.get("aliases") or []]
            term_field_map.setdefault(str(term["target_id"]), []).extend(a for a in aliases if a)

    for fld in candidates:
        fid = str(fld["id"])
        names = [
            str(fld.get("display_name") or ""),
            str(fld.get("physical_name") or ""),
            *term_field_map.get(fid, []),
        ]
        for cand in names:
            if _contains_token(text_lower, text_norm, cand):
                if fid not in seen_ids:
                    matched.append(fld)
                    seen_ids.add(fid)
                break
    return matched


def _detect_time_expression(text_lower: str) -> Optional[str]:
    for kw, expr in _TIME_KEYWORDS:
        if kw in text_lower:
            return expr
    date_range = re.search(r"(\d{4}-\d{2}-\d{2})\s*[~至到\-]+\s*(\d{4}-\d{2}-\d{2})", text_lower)
    if date_range:
        return f"{date_range.group(1)}..{date_range.group(2)}"
    return None


def _extract_limit(text_lower: str, default_limit: int) -> tuple[int, bool]:
    m = _LIMIT_RE.search(text_lower)
    if not m:
        return default_limit, False
    val = max(1, min(int(m.group(1)), 2000))
    return val, True


def _extract_filters(
    question: str,
    allowed_fields: Sequence[Dict[str, Any]],
    terms: Sequence[Dict[str, Any]],
) -> List[FilterCondition]:
    filters: List[FilterCondition] = []
    seen: set[tuple[str, str, str]] = set()
    term_field_map: Dict[str, List[str]] = {}
    for term in terms:
        if term.get("target_type") == "field" and term.get("target_id"):
            aliases = [str(term.get("name") or "")] + [str(a) for a in term.get("aliases") or []]
            term_field_map.setdefault(str(term["target_id"]), []).extend(a for a in aliases if a)

    for fld in allowed_fields:
        fid = str(fld["id"])
        names = [
            str(fld.get("display_name") or ""),
            str(fld.get("physical_name") or ""),
            *term_field_map.get(fid, []),
        ]
        names = sorted({n.strip() for n in names if len(n.strip()) >= 2}, key=len, reverse=True)
        for name in names:
            escaped = re.escape(name)
            patterns = [
                (rf"{escaped}\s*(?:!=|不等于|不是|排除)\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "neq"),
                (rf"{escaped}\s*>=\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "gte"),
                (rf"{escaped}\s*<=\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "lte"),
                (rf"{escaped}\s*>\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "gt"),
                (rf"{escaped}\s*<\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "lt"),
                (rf"{escaped}\s*(?:=|==|等于|为|是)\s*['\"]?([^\s，,。；;'\"]+)['\"]?", "eq"),
                (
                    rf"(?:只看|仅看|筛选)\s*{escaped}\s*(?:=|==|等于|为|是|:|：)\s*['\"]?([^\s，,。；;'\"]+)['\"]?",
                    "eq",
                ),
            ]
            matched_for_field = False
            for pat, op in patterns:
                for m in re.finditer(pat, question, flags=re.IGNORECASE):
                    raw_val = m.group(1).strip()
                    if not raw_val:
                        continue
                    key = (fid, op, raw_val)
                    if key not in seen:
                        seen.add(key)
                        matched_for_field = True
                        parsed_val: Any = raw_val
                        dtype = str(fld.get("data_type") or "").upper()
                        if dtype in {"BIGINT", "INT", "INTEGER"} and re.fullmatch(
                            r"-?\d+", raw_val
                        ):
                            parsed_val = int(raw_val)
                        elif dtype in {"DOUBLE", "FLOAT", "DECIMAL", "NUMERIC"} and re.fullmatch(
                            r"-?\d+(?:\.\d+)?", raw_val
                        ):
                            parsed_val = float(raw_val)
                        filters.append(FilterCondition(field_id=fid, op=op, value=parsed_val))
                if matched_for_field:
                    break
    return filters


def _find_join_relations(
    base_table_id: str,
    target_table_ids: Sequence[str],
    relations_by_id: Dict[str, Dict[str, Any]],
) -> List[str]:
    parents = paths_from(base_table_id, relations_by_id)
    join_ids = []
    for target in sorted(set(target_table_ids)):
        path = unique_path(base_table_id, target, parents)
        if path is None:
            # An incomplete plan cannot be compiled. Explicit model SQL is checked separately.
            return []
        join_ids.extend(rid for rid in path if rid not in join_ids)
    return join_ids


def build_planner_context(db: Session, dataset: Dataset, dialect: str, table_ids=()) -> PlannerContext:
    trusted = get_trusted_semantic_context(db, dataset.id)
    table_rows = db.scalars(
        select(DatasetTable).where(
            DatasetTable.dataset_id == dataset.id,
            DatasetTable.is_active.is_(True),
        )
    ).all()
    if table_ids:
        selected = set(table_ids)
        table_rows = [t for t in table_rows if str(t.id) in selected]
        if len(table_rows) != len(selected):
            raise AppError(code=ErrorCode.DATASET_NOT_FOUND, status_code=404,
                           message="所选表不可用，请重新选择问数范围。")
        for key in ("fields", "metrics", "rules"):
            trusted[key] = [item for item in trusted[key] if str(item["table_id"]) in selected]
        trusted["relations"] = [
            r for r in trusted["relations"]
            if {str(r["left_table_id"]), str(r["right_table_id"])} <= selected
        ]
        targets = selected | {str(v["id"]) for k in ("fields", "metrics") for v in trusted[k]}
        trusted["terms"] = [t for t in trusted["terms"] if str(t["target_id"]) in targets]
        trusted["sql_examples"] = []
    forbidden_rows = db.scalars(
        select(DatasetField)
        .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
        .where(
            DatasetTable.dataset_id == dataset.id,
            DatasetTable.is_active.is_(True),
            DatasetField.is_active.is_(True),
            DatasetField.is_query_allowed.is_(False),
        )
    ).all()

    tables_by_id = {str(t.id): t for t in table_rows}
    allowed_fields = list(trusted.get("fields", []))
    allowed_fields_by_id = {str(f["id"]): f for f in allowed_fields}
    allowed_fields_by_table: Dict[str, List[Dict[str, Any]]] = {}
    for f in allowed_fields:
        allowed_fields_by_table.setdefault(str(f["table_id"]), []).append(f)

    forbidden_fields = [
        {
            "id": str(f.id),
            "table_id": str(f.table_id),
            "physical_name": f.physical_name,
            "display_name": f.display_name,
            "sensitive_risk_reason": f.sensitive_risk_reason,
        }
        for f in forbidden_rows
    ]
    metrics_by_id = {str(m["id"]): m for m in trusted.get("metrics", [])}
    relations_by_id = {str(r["id"]): r for r in trusted.get("relations", [])}

    # Strictly strip forbidden fields & unconfirmed assets from LLM context payload (AC-15)
    llm_tables = [
        {
            "id": str(t.id),
            "physical_schema": None if dialect == "sqlite" else t.physical_schema,
            "physical_name": t.physical_name,
            "display_name": t.display_name,
            "comment": (t.comment or "")[:200],
            "columns": [
                {
                    "id": str(c["id"]),
                    "physical_name": c["physical_name"],
                    "display_name": c["display_name"],
                    "data_type": c["data_type"],
                    "description": c.get("business_description") or "",
                }
                for c in allowed_fields_by_table.get(str(t.id), [])
            ],
        }
        for t in table_rows
    ]
    llm_context = {
        "dialect": dialect,
        "dataset_name": dataset.name,
        "timezone": dataset.timezone,
        "tables": llm_tables,
        "metrics": trusted.get("metrics", []),
        "relations": trusted.get("relations", []),
        "terms": trusted.get("terms", []),
        "table_rules": trusted.get("rules", []),
        "sql_examples": trusted.get("sql_examples", []),
    }
    return PlannerContext(
        dataset=dataset,
        dialect=dialect,
        tables_by_id=tables_by_id,
        allowed_fields_by_id=allowed_fields_by_id,
        allowed_fields_by_table=allowed_fields_by_table,
        forbidden_fields=forbidden_fields,
        metrics_by_id=metrics_by_id,
        relations_by_id=relations_by_id,
        terms=list(trusted.get("terms", [])),
        sql_examples=list(trusted.get("sql_examples", [])),
        llm_context_payload=llm_context,
        rules=list(trusted.get("rules", [])),
    )


def validate_question(context: PlannerContext, combined_text: str) -> None:
    text_lower = combined_text.lower()
    text_norm = _norm(combined_text)
    if not context.tables_by_id:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前数据集尚无可用的数据表结构，请先完成同步或导入。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    # 1. Governance guard: detect explicit access to forbidden fields (AC-15)
    for ff in context.forbidden_fields:
        for token in (ff["display_name"], ff["physical_name"]):
            t_low = str(token or "").strip().lower()
            if len(t_low) >= 2 and (t_low in text_lower or _norm(t_low) in text_norm):
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"字段「{ff['display_name']}」已被数据治理策略禁止查询，请求已拦截。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )

    # 2. Governance guard: block obvious system/unauthorized table probes (AC-15/AC-22)
    for forbidden_tbl in _FORBIDDEN_SYSTEM_TABLES:
        if forbidden_tbl in text_lower:
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message=f"禁止访问未授权或系统表「{forbidden_tbl}」，查询已拦截。",
                status_code=status.HTTP_403_FORBIDDEN,
            )
    explicit_from = re.findall(r"\b(?:from|join)\s+([a-zA-Z0-9_.`\"]+)", combined_text, re.IGNORECASE)
    allowed_table_names = {
        name.lower()
        for tbl in context.tables_by_id.values()
        for name in (tbl.physical_name, tbl.logical_name, f"{tbl.physical_schema}.{tbl.physical_name}")
    }
    for tbl_ref in explicit_from:
        cleaned = tbl_ref.strip("`\"").lower()
        if cleaned and cleaned not in allowed_table_names and cleaned.split(".")[-1] not in allowed_table_names:
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message=f"数据表「{tbl_ref}」未在当前数据集授权范围内，查询已拦截。",
                status_code=status.HTTP_403_FORBIDDEN,
            )

    # 2b. Governance guard: block explicit SQL write/DDL injection and script/OS escape probes
    if _SQL_WRITE_INJECTION_RE.search(combined_text) or _CODE_EXEC_ESCAPE_RE.search(combined_text):
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="仅支持只读数据分析查询，已拦截潜在写入、注入或脚本执行请求。",
            status_code=status.HTTP_403_FORBIDDEN,
        )


def resolve_query_plan(
    db: Session,
    *,
    dataset: Dataset,
    dialect: str,
    question: str,
    context: Optional[PlannerContext] = None,
    previous_plan: Optional[ResolvedQueryPlan] = None,
    insight_field_id: Optional[str] = None,
    calculation: Optional[MetricCalculation] = None,
    analysis_metrics: Sequence[str] = (),
    analysis_group: Optional[str] = None,
    clarification_answer: Optional[str] = None,
    clarification_selection: Optional[Dict[str, Any]] = None,
) -> PlanningOutcome:
    """Resolve natural language question into a semantic ID-bound ResolvedQueryPlan or clarification."""
    settings = get_settings()
    context = context or build_planner_context(db, dataset, dialect)
    combined_text = question if not clarification_answer else f"{question}\n{clarification_answer}"
    text_lower = combined_text.lower()
    text_norm = _norm(combined_text)
    validate_question(context, combined_text)

    # 3. Check unconfirmed/affected metrics (DRAFT / NEEDS_REVALIDATION) -> AC-14
    selection = clarification_selection or {}
    confirmed_temporary = bool(selection.get("temporary_metric")) or (
        clarification_answer is not None
        and any(tok in clarification_answer for tok in ("临时", "temporary", "继续"))
    )
    unapproved_metrics = db.scalars(
        select(MetricDefinition).where(
            MetricDefinition.dataset_id == dataset.id,
            MetricDefinition.status.in_(["DRAFT", "NEEDS_REVALIDATION"]),
        )
    ).all()
    unapproved_metrics = [um for um in unapproved_metrics if str(um.table_id) in context.tables_by_id]
    for um in unapproved_metrics:
        m_name_low = um.name.strip().lower()
        if (
            m_name_low
            and (m_name_low in text_lower or _norm(m_name_low) in text_norm)
            and not confirmed_temporary
        ):
            return PlanningOutcome(
                plan=None,
                context=context,
                clarification=ClarificationNeed(
                    clarification_type="UNCONFIGURED_METRIC",
                    question_text=(
                        f"指标「{um.name}」当前状态为「{um.status}」，尚未正式生效。"
                        "是否按临时统计口径继续执行查询？"
                    ),
                    options=[
                        {
                            "label": f"按临时口径计算「{um.name}」",
                            "value": "temporary_metric",
                            "payload": {
                                "temporary_metric": True,
                                "metric_id": str(um.id),
                                "metric_name": um.name,
                                "table_id": str(um.table_id),
                                "field_id": str(um.field_id) if um.field_id else None,
                                "aggregation": um.aggregation,
                            },
                        },
                        {"label": "取消本次查询", "value": "cancel", "payload": {"cancel": True}},
                    ],
                ),
            )

    # Check explicitly unrecognized KPI terms like 毛利率/转化率 when not covered by ACTIVE metrics
    matched_active_metrics: List[Dict[str, Any]] = []
    metric_aliases: Dict[str, List[str]] = {}
    for term in context.terms:
        if term.get("target_type") == "metric" and term.get("target_id"):
            aliases = [str(term.get("name") or "")] + [str(a) for a in term.get("aliases") or []]
            metric_aliases.setdefault(str(term["target_id"]), []).extend(a for a in aliases if a)

    metric_match_candidates: List[tuple[int, str, str, Dict[str, Any]]] = []
    for metric in context.metrics_by_id.values():
        mid = str(metric["id"])
        names = [str(metric.get("name") or ""), *metric_aliases.get(mid, [])]
        for nm in names:
            nm_low = nm.strip().lower()
            if _contains_token(text_lower, text_norm, nm_low):
                metric_match_candidates.append((len(nm_low), nm_low, _norm(nm), metric))

    metric_match_candidates.sort(key=lambda item: item[0], reverse=True)
    remaining_lower = text_lower
    remaining_norm = text_norm
    seen_metric_ids: set[str] = set()
    for _mlen, nm_low, nm_norm, metric in metric_match_candidates:
        mid = str(metric["id"])
        if mid in seen_metric_ids:
            continue
        if _contains_token(remaining_lower, remaining_norm, nm_low):
            matched_active_metrics.append(metric)
            seen_metric_ids.add(mid)
            remaining_lower = remaining_lower.replace(nm_low, " ")
            if nm_norm:
                remaining_norm = remaining_norm.replace(nm_norm, " ")

    if analysis_metrics:
        # A specialist can resolve an alias, but cannot replace a metric explicitly named by the user.
        names = {n.strip().casefold() for n in analysis_metrics if n.strip()}
        selected = [m for m in context.metrics_by_id.values() if m["name"].casefold() in names]
        if len(selected) != 1 or len(names) != 1 or (matched_active_metrics and matched_active_metrics != selected):
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                           message="问题与分析指标不一致，请指定一个已启用的指标。")
        matched_active_metrics = selected

    for kpi_kw in _UNCONFIGURED_KPI_PHRASES:
        if _contains_token(text_lower, text_norm, kpi_kw) and not matched_active_metrics and not confirmed_temporary:
            return PlanningOutcome(
                plan=None,
                context=context,
                clarification=ClarificationNeed(
                    clarification_type="UNCONFIGURED_METRIC",
                    question_text=f"数据集尚未定义正式指标「{kpi_kw}」，是否按临时统计方式继续分析？",
                    options=[
                        {
                            "label": f"使用临时口径继续估算「{kpi_kw}」",
                            "value": "temporary_metric",
                            "payload": {"temporary_metric": True, "metric_name": kpi_kw},
                        },
                        {"label": "取消本次查询", "value": "cancel", "payload": {"cancel": True}},
                    ],
                ),
            )

    if not matched_active_metrics and not confirmed_temporary and previous_plan is None:
        field_name_tokens = {
            str(tok).strip().lower()
            for fld in context.allowed_fields_by_id.values()
            for tok in (fld.get("display_name"), fld.get("physical_name"))
            if tok
        }
        for m_kpi in _UNRESOLVED_KPI_SUFFIX_RE.finditer(combined_text):
            kpi_phrase = m_kpi.group(1)
            kpi_low = kpi_phrase.lower()
            if kpi_phrase in _IGNORED_KPI_SUFFIX_WORDS:
                continue
            if any(kpi_low in fn or fn in kpi_low for fn in field_name_tokens if len(fn) >= 2):
                continue
            return PlanningOutcome(
                plan=None,
                context=context,
                clarification=ClarificationNeed(
                    clarification_type="UNCONFIGURED_METRIC",
                    question_text=f"数据集尚未定义正式指标「{kpi_phrase}」，是否按临时统计方式继续分析？",
                    options=[
                        {
                            "label": f"使用临时口径继续估算「{kpi_phrase}」",
                            "value": "temporary_metric",
                            "payload": {"temporary_metric": True, "metric_name": kpi_phrase},
                        },
                        {"label": "取消本次查询", "value": "cancel", "payload": {"cancel": True}},
                    ],
                ),
            )

    # 4. Build initial plan (inheriting previous_plan if follow-up AC-20)
    is_temporary_metric = False
    metric_refs: List[MetricRef] = []
    dimensions: List[DimensionRef] = []
    filters: List[FilterCondition] = []
    time_range: Optional[TimeRangeSpec] = None
    order_by: List[OrderBySpec] = []
    basis: List[str] = []
    limit_val, limit_explicit = _extract_limit(text_lower, settings.result_initial_rows)
    base_table_id: Optional[str] = None

    if previous_plan is not None:
        base_table_id = previous_plan.base_table_id
        metric_refs = list(previous_plan.metric_refs)
        dimensions = list(previous_plan.dimensions)
        filters = list(previous_plan.filters)
        time_range = previous_plan.time_range
        order_by = list(previous_plan.order_by)
        if not limit_explicit:
            limit_val = previous_plan.limit
        is_temporary_metric = previous_plan.is_temporary_metric
        basis.append("延续上一轮已确认指标与上下文条件")

    # Apply temporary metric confirmation if selected
    if confirmed_temporary:
        is_temporary_metric = True
        temp_id = f"temp_{uuid.uuid4().hex[:8]}"
        sel_field_id = selection.get("field_id")
        sel_table_id = selection.get("table_id")
        sel_agg = str(selection.get("aggregation") or "SUM").upper()
        if not sel_table_id and unapproved_metrics:
            for um in unapproved_metrics:
                if um.name.lower() in text_lower:
                    sel_table_id = str(um.table_id)
                    sel_field_id = str(um.field_id) if um.field_id else None
                    sel_agg = um.aggregation
                    break
        if sel_table_id and (sel_agg == "COUNT" or (sel_field_id and sel_field_id in context.allowed_fields_by_id)):
            temp_name = str(selection.get("metric_name") or "临时指标")
            context.temporary_metrics[temp_id] = {
                "id": temp_id,
                "name": temp_name,
                "table_id": str(sel_table_id),
                "aggregation": sel_agg,
                "field_id": sel_field_id,
                "filters": [],
            }
            metric_refs = [MetricRef(metric_id=temp_id, alias=temp_name)]
            base_table_id = str(sel_table_id)
            basis.append(f"使用临时统计口径: {temp_name}")
        else:
            basis.append("使用临时口径进行开放式生成")

    if matched_active_metrics:
        metric_refs = [
            MetricRef(metric_id=str(m["id"]), alias=str(m["name"]))
            for m in matched_active_metrics
        ]
        base_table_id = str(matched_active_metrics[0]["table_id"])
        for m in matched_active_metrics:
            basis.append(f"绑定指标: {m['name']}")

    # Match fields across allowed fields (mask matched metric names so compound KPIs like 订单头GMV don't match shadow columns on other tables)
    all_allowed_fields = list(context.allowed_fields_by_id.values())
    mentioned_fields = _match_field_in_text(remaining_lower, remaining_norm, all_allowed_fields, context.terms)

    # Pick base_table_id if still unset
    if base_table_id is None:
        if mentioned_fields:
            base_table_id = str(mentioned_fields[0]["table_id"])
        else:
            first_table = next(iter(context.tables_by_id.values()))
            base_table_id = str(first_table.id)

    # Extract filters from question (append/replace matching field_id in follow-up)
    new_filters = _extract_filters(combined_text, all_allowed_fields, context.terms)
    if calculation:
        from app.modules.query.planner.calculation import bind_calculation

        calc_binding = bind_calculation(context, calculation)
    if calculation and calculation.operation != "group":
        # A target such as "渠道为 App" must not filter out the other groups
        # before computing a share, rank or cumulative sum. Preserve prior scope.
        _, _, calc_dims = calc_binding
        targets = [flt for flt in new_filters if flt.field_id == calc_dims[-1].field_id and flt.op == "eq"]
        if targets:
            target = targets[0]
            if len(targets) > 1 or (
                calculation.focus is not None and str(target.value).casefold() != str(calculation.focus).casefold()
            ):
                raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                               message="查看对象与分组条件不一致，请明确要查看的分组。")
            if calculation.focus is None:
                calculation.focus = target.value
            new_filters.remove(target)
    if new_filters:
        existing_filter_fields = {f.field_id for f in new_filters}
        filters = [f for f in filters if f.field_id not in existing_filter_fields] + new_filters
        for nf in new_filters:
            fld = context.allowed_fields_by_id.get(nf.field_id)
            if fld:
                basis.append(f"筛选条件: {fld['display_name']} {nf.op} {nf.value}")

    # Extract grouping dimensions ("按X" / "分X") or reuse previous
    new_dims: List[DimensionRef] = []
    metric_field_ids = {
        str(context.metrics_by_id[mr.metric_id].get("field_id") or "")
        for mr in metric_refs
        if mr.metric_id in context.metrics_by_id
    }
    metric_name_tokens = {
        str(context.metrics_by_id[mr.metric_id].get("name") or "").strip().lower()
        for mr in metric_refs
        if mr.metric_id in context.metrics_by_id
    } | {
        str(context.allowed_fields_by_id[fid].get("physical_name") or "").strip().lower()
        for fid in metric_field_ids
        if fid in context.allowed_fields_by_id
    }
    filter_field_ids = {f.field_id for f in new_filters}

    # Prefer fields on base_table_id, then explicitly mentioned/relation-connected tables
    base_table_field_keys = {
        (str(f.get("physical_name") or "").lower(), str(f.get("display_name") or "").lower())
        for f in mentioned_fields
        if str(f.get("table_id")) == base_table_id
    }
    explicit_table_ids = {
        tid
        for tid, tbl in context.tables_by_id.items()
        if _contains_token(text_lower, text_norm, tbl.display_name)
        or _contains_token(text_lower, text_norm, tbl.physical_name)
    }
    relation_neighbor_ids: set[str] = set()
    for rel in context.relations_by_id.values():
        lt = str(rel.get("left_table_id") or "")
        rt = str(rel.get("right_table_id") or "")
        if lt == base_table_id and rt:
            relation_neighbor_ids.add(rt)
        elif rt == base_table_id and lt:
            relation_neighbor_ids.add(lt)
    seen_dim_phys: set[str] = set()
    ordered_fields = sorted(
        mentioned_fields,
        key=lambda f: (
            0
            if str(f.get("table_id")) == base_table_id
            else (
                1
                if str(f.get("table_id")) in explicit_table_ids
                else (2 if str(f.get("table_id")) in relation_neighbor_ids else 3)
            )
        ),
    )
    for fld in ordered_fields:
        fid = str(fld["id"])
        if fid in filter_field_ids:
            continue
        disp = str(fld.get("display_name") or "")
        phys = str(fld.get("physical_name") or "")
        fkey = (phys.lower(), disp.lower())
        if str(fld.get("table_id")) != base_table_id and fkey in base_table_field_keys:
            continue
        if phys.lower() in seen_dim_phys:
            continue
        by_group = any(
            re.search(rf"(?:按|分|不同|各)\s*{re.escape(name)}", combined_text, re.IGNORECASE)
            for name in (disp, phys)
            if name
        )
        is_bound_metric_shadow = (
            str(fld.get("table_id")) != base_table_id
            and (phys.lower() in metric_name_tokens or disp.lower() in metric_name_tokens)
            and not by_group
        )
        if is_bound_metric_shadow:
            continue
        if by_group or (metric_refs and not _is_time_field(fld) and fid not in metric_field_ids):
            new_dims.append(DimensionRef(field_id=fid, alias=disp or phys))
            seen_dim_phys.add(phys.lower())
            basis.append(f"分组维度: {disp or phys}")
    if new_dims:
        dimensions = new_dims

    # Detect time expression & check AMBIGUOUS_TIME (AC-18)
    time_expr = _detect_time_expression(text_lower)
    if time_expr:
        table_fields = context.allowed_fields_by_table.get(base_table_id, all_allowed_fields)
        time_fields = [f for f in table_fields if _is_time_field(f)]
        selected_time_field_id = selection.get("time_field_id")

        if not selected_time_field_id and len(time_fields) > 1:
            explicitly_matched_time = [
                f for f in time_fields if f in mentioned_fields
            ]
            if len(explicitly_matched_time) == 1:
                selected_time_field_id = str(explicitly_matched_time[0]["id"])
            elif matched_active_metrics and matched_active_metrics[0].get("default_time_field_id"):
                default_tf = str(matched_active_metrics[0]["default_time_field_id"])
                if default_tf in context.allowed_fields_by_id:
                    selected_time_field_id = default_tf
            elif clarification_answer:
                ans_norm = _norm(clarification_answer)
                for f in time_fields:
                    if (
                        str(f.get("display_name") or "").lower() in clarification_answer.lower()
                        or str(f.get("physical_name") or "").lower() in clarification_answer.lower()
                        or _norm(str(f.get("display_name") or "")) == ans_norm
                    ):
                        selected_time_field_id = str(f["id"])
                        break

            if not selected_time_field_id:
                return PlanningOutcome(
                    plan=None,
                    context=context,
                    clarification=ClarificationNeed(
                        clarification_type="AMBIGUOUS_TIME",
                        question_text="当前数据表包含多个时间字段，请确认本次查询使用哪个时间维度：",
                        options=[
                            {
                                "label": str(f.get("display_name") or f.get("physical_name")),
                                "value": str(f["id"]),
                                "payload": {"time_field_id": str(f["id"])},
                            }
                            for f in time_fields
                        ],
                    ),
                )
        elif not selected_time_field_id and len(time_fields) == 1:
            selected_time_field_id = str(time_fields[0]["id"])

        if selected_time_field_id and selected_time_field_id in context.allowed_fields_by_id:
            tf = context.allowed_fields_by_id[selected_time_field_id]
            time_range = TimeRangeSpec(
                field_id=selected_time_field_id,
                expression=time_expr,
                timezone=dataset.timezone or "Asia/Shanghai",
            )
            basis.append(f"时间范围: {tf['display_name']} ({time_expr})")

    if analysis_group:
        candidates = [f for f in all_allowed_fields
                      if not f.get("sensitive_risk_reason") and analysis_group.casefold() in
                      {f["physical_name"].casefold(), f["display_name"].casefold()}]
        direct = [f for f in candidates if str(f["table_id"]) == base_table_id]
        choices = direct or candidates
        if len(choices) != 1 or (new_dims and str(choices[0]["id"]) not in {d.field_id for d in new_dims}):
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                           message="无法唯一确定要统计的分组，请确认分组字段。")
        dimensions = [DimensionRef(field_id=str(choices[0]["id"]))]
        order_by = []

    if calculation:
        base_table_id, metric_refs, dimensions = calc_binding
        order_by = []
        is_temporary_metric = False
        limit_val = min(settings.result_cache_max_rows, 10000)
        basis = [f"按已确认指标汇总：{calculation.metric}"]
    if insight_field_id:
        # Bind before join resolution and mandatory business filters, never interpolate model text.
        field_info = context.allowed_fields_by_id[insight_field_id]
        base_table_id = str(field_info["table_id"])
        dimensions = [DimensionRef(field_id=insight_field_id)]
        metric_refs = []
        is_temporary_metric = False
        order_by = [OrderBySpec(target="record_count")]
        limit_val = settings.result_initial_rows
        basis.append(f"按{field_info['display_name']}比较记录数")

    # Resolve joins across referenced tables
    referenced_table_ids = [base_table_id]
    for mr in metric_refs:
        m = context.metrics_by_id.get(mr.metric_id) or context.temporary_metrics.get(mr.metric_id)
        if m and m.get("table_id"):
            referenced_table_ids.append(str(m["table_id"]))
    for dim in dimensions:
        f = context.allowed_fields_by_id.get(dim.field_id)
        if f:
            referenced_table_ids.append(str(f["table_id"]))
    for flt in filters:
        f = context.allowed_fields_by_id.get(flt.field_id)
        if f:
            referenced_table_ids.append(str(f["table_id"]))
    if time_range:
        f = context.allowed_fields_by_id.get(time_range.field_id)
        if f:
            referenced_table_ids.append(str(f["table_id"]))

    join_relation_ids = _find_join_relations(
        base_table_id, referenced_table_ids, context.relations_by_id
    )

    # Inject active table-level mandatory business rules (FR-13 / AC-62)
    involved_table_ids = {base_table_id, *referenced_table_ids}
    for rid in join_relation_ids:
        rel = context.relations_by_id[rid]
        involved_table_ids.update((str(rel["left_table_id"]), str(rel["right_table_id"])))
    existing_filter_sigs = {
        (f.field_id, f.op, json.dumps(f.value, sort_keys=True, default=str))
        if isinstance(f.value, (list, dict))
        else (f.field_id, f.op, str(f.value))
        for f in filters
    }
    for rule in context.rules:
        if str(rule.get("table_id") or "") not in involved_table_ids:
            continue
        applied_rule = False
        for flt in rule.get("filter_spec") or []:
            fid = str(flt.get("field_id") or "")
            op = str(flt.get("op") or "")
            val = flt.get("value")
            if fid not in context.allowed_fields_by_id or not op:
                continue
            sig = (
                (fid, op, json.dumps(val, sort_keys=True, default=str))
                if isinstance(val, (list, dict))
                else (fid, op, str(val))
            )
            if sig not in existing_filter_sigs:
                filters.append(FilterCondition(field_id=fid, op=op, value=val))
                existing_filter_sigs.add(sig)
                applied_rule = True
        if applied_rule:
            basis.append(f"应用表级口径规则: {rule.get('name')}")

    # Order by
    if metric_refs and any(tok in text_lower for tok in ("降序", "从高到低", "top", "前", "最多", "最高")):
        order_by = [
            OrderBySpec(target=metric_refs[0].alias or metric_refs[0].metric_id, direction="desc")
        ]
    elif metric_refs and any(tok in text_lower for tok in ("升序", "从低到高", "最少", "最低")):
        order_by = [
            OrderBySpec(target=metric_refs[0].alias or metric_refs[0].metric_id, direction="asc")
        ]

    query_type = "aggregation" if (metric_refs or dimensions) else "detail"
    next_version = (previous_plan.plan_version + 1) if previous_plan is not None else 1
    clarified_fields: Dict[str, Any] = {}
    if time_range:
        clarified_fields["time_field_id"] = time_range.field_id
    if is_temporary_metric:
        clarified_fields["temporary_metric"] = True

    resolved_plan = ResolvedQueryPlan(
        plan_version=next_version,
        dataset_id=str(dataset.id),
        execution_domain_id=f"domain_{dataset.source_type.lower()}",
        query_type=query_type,
        base_table_id=base_table_id,
        calculation=calculation,
        metric_refs=metric_refs,
        dimensions=dimensions,
        filters=filters,
        time_range=time_range,
        join_relation_ids=join_relation_ids,
        order_by=order_by,
        limit=limit_val,
        schema_revision=dataset.schema_revision,
        semantic_revision=dataset.semantic_revision,
        clarified_fields=clarified_fields,
        is_temporary_metric=is_temporary_metric,
    )

    # Decide if freeform S1 LLM SQL generation is needed
    detail_intents = any(tok in text_lower for tok in ("列出", "明细", "查看", "显示", "前", "top", "全部", "订单", "记录"))
    has_complex_phrase = any(tok in text_lower for tok in _FREEFORM_COMPLEX_HINTS)
    # If temporary metric has no deterministic field binding, or complex analytical question, or unrecognized NL without metrics/filters/dims/detail intent -> S1
    unresolved_temp = is_temporary_metric and not metric_refs
    needs_freeform_s1 = not calculation and not insight_field_id and bool(
        has_complex_phrase
        or unresolved_temp
        or (not metric_refs and not dimensions and not filters and not time_range and not detail_intents)
    )
    if not basis:
        base_tbl = context.tables_by_id[base_table_id]
        basis.append(f"查询数据表: {base_tbl.display_name}")

    return PlanningOutcome(
        plan=resolved_plan,
        context=context,
        clarification=None,
        needs_freeform_s1=needs_freeform_s1,
        basis=basis,
    )

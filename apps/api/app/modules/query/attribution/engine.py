from __future__ import annotations

import itertools
import json
import math
import re
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

import sqlalchemy as sa
from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import encrypt_secret
from app.core.errors import AppError, ErrorCode
from app.modules.query.execution.executor import MySQLQueryRunner, execute_readonly_sql
from app.modules.query.execution.result_processor import redact_sql_for_display
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s0_compiler import (
    _build_filter_clause,
    _compile_dialect,
    _sa_table,
)
from app.modules.query.models import QueryExecution
from app.modules.query.planner.service import PlannerContext
from app.modules.query.schemas import FilterCondition

if TYPE_CHECKING:
    from app.modules.query.agents.harness import ExecutionHarness
    from app.modules.query.agents.intent_agent import IntentPacket


def decompose_multiplicative_change(
    base_factors: Dict[str, float],
    curr_factors: Dict[str, float],
) -> tuple[Dict[str, float], str]:
    """Decompose multiplicative V1 - V0 using LMDI with exact Shapley fallback on <= 0 boundaries (AC-65)."""
    names = list(base_factors.keys())
    if not names:
        return {}, "LMDI"

    v0 = 1.0
    v1 = 1.0
    all_positive = True
    for name in names:
        b = float(base_factors[name])
        c = float(curr_factors[name])
        v0 *= b
        v1 *= c
        if b <= 0.0 or c <= 0.0:
            all_positive = False

    if v0 <= 0.0 or v1 <= 0.0:
        all_positive = False

    if all_positive:
        if abs(v1 - v0) < 1e-12:
            log_mean = v0
        else:
            ratio = v1 / v0
            log_mean = v0 if abs(ratio - 1.0) < 1e-12 else (v1 - v0) / math.log(ratio)
        contributions = {
            name: log_mean * math.log(float(curr_factors[name]) / float(base_factors[name]))
            for name in names
        }
        return contributions, "LMDI"

    # Symmetric chain-substitution Shapley mean (exact for any zero or negative values)
    n = len(names)
    contributions = {name: 0.0 for name in names}
    if n <= 6:
        perms = list(itertools.permutations(names))
        weight = 1.0 / len(perms)
        for perm in perms:
            state = {k: float(base_factors[k]) for k in names}
            prev_prod = 1.0
            for k in names:
                prev_prod *= state[k]
            for factor_name in perm:
                state[factor_name] = float(curr_factors[factor_name])
                next_prod = 1.0
                for k in names:
                    next_prod *= state[k]
                contributions[factor_name] += (next_prod - prev_prod) * weight
                prev_prod = next_prod
    else:
        # Forward + backward symmetric average fallback if > 6 factors
        for seq in (names, list(reversed(names))):
            state = {k: float(base_factors[k]) for k in names}
            prev_prod = 1.0
            for k in names:
                prev_prod *= state[k]
            for factor_name in seq:
                state[factor_name] = float(curr_factors[factor_name])
                next_prod = 1.0
                for k in names:
                    next_prod *= state[k]
                contributions[factor_name] += (next_prod - prev_prod) * 0.5
                prev_prod = next_prod
    return contributions, "SHAPLEY_FALLBACK"


def decompose_ratio_change(
    base_num: float,
    base_den: float,
    curr_num: float,
    curr_den: float,
) -> tuple[Dict[str, float], str]:
    """Exact 2-factor Shapley decomposition of ratio (num / den) with safe zero denominators."""
    def _safe_div(n: float, d: float) -> float:
        return 0.0 if abs(d) < 1e-12 else n / d

    r00 = _safe_div(base_num, base_den)
    r10 = _safe_div(curr_num, base_den)
    r01 = _safe_div(base_num, curr_den)
    r11 = _safe_div(curr_num, curr_den)

    num_effect = 0.5 * ((r10 - r00) + (r11 - r01))
    den_effect = 0.5 * ((r01 - r00) + (r11 - r10))
    return {"numerator": num_effect, "denominator": den_effect}, "SHAPLEY_RATIO"


def _compile_sa_stmt(stmt: sa.Select[Any], dialect_name: str) -> tuple[str, Dict[str, Any]]:
    compiled = stmt.compile(dialect=_compile_dialect(dialect_name))
    sql_text = re.sub(r"\s+", " ", str(compiled)).strip()
    return sql_text, dict(compiled.params or {})


def _normalize_period_token(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if "T" in s and len(s) >= 10:
        return s[:10]
    if " " in s and re.match(r"^\d{4}-\d{2}-\d{2}\s", s):
        return s[:10]
    return s


def _resolve_time_field(metric: Dict[str, Any], context: PlannerContext) -> Dict[str, Any]:
    tid = str(metric["table_id"])
    table_fields = context.allowed_fields_by_table.get(tid, [])
    default_tf_id = metric.get("default_time_field_id")
    if default_tf_id and str(default_tf_id) in context.allowed_fields_by_id:
        return context.allowed_fields_by_id[str(default_tf_id)]

    for f in table_fields:
        dtype = str(f.get("data_type") or "").upper()
        pname = str(f.get("physical_name") or "").lower()
        dname = str(f.get("display_name") or "").lower()
        if any(m in dtype for m in ("DATE", "TIME", "TIMESTAMP")) or any(
            k in f"{pname} {dname}"
            for k in ("period", "month", "date", "day", "bizdate", "dt", "月份", "日期", "时间")
        ):
            return f

    raise AppError(
        code=ErrorCode.VALIDATION_ERROR,
        message=f"指标「{metric['name']}」所属数据表缺少可用于周期对比的时间或日期字段，无法自动归因。",
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


def _mandatory_filters(metric: Dict[str, Any], context: PlannerContext) -> List[FilterCondition]:
    tid = str(metric["table_id"])
    collected: List[FilterCondition] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in metric.get("filters") or []:
        if isinstance(raw, dict) and raw.get("field_id") and raw.get("op"):
            fc = FilterCondition(field_id=str(raw["field_id"]), op=raw["op"], value=raw.get("value"))
            sig = (fc.field_id, fc.op, str(fc.value))
            if sig not in seen:
                seen.add(sig)
                collected.append(fc)
    for rule in context.rules:
        if str(rule.get("table_id") or "") != tid:
            continue
        for raw in rule.get("filter_spec") or []:
            if isinstance(raw, dict) and raw.get("field_id") and raw.get("op"):
                fc = FilterCondition(
                    field_id=str(raw["field_id"]), op=raw["op"], value=raw.get("value")
                )
                sig = (fc.field_id, fc.op, str(fc.value))
                if sig not in seen:
                    seen.add(sig)
                    collected.append(fc)
    return collected


def _aggregate_sum(
    values: Dict[str, Any],
    *,
    prefix: str,
    fields_list: Sequence[Tuple[str, str]],
) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for _fid, phys in fields_list:
        val = values.get(f"{prefix}_{phys}")
        out[phys] = float(val or 0.0)
    return out


def _pick_top_driver(nodes: List[Dict[str, Any]], total_delta: float) -> Optional[Dict[str, Any]]:
    if not nodes:
        return None
    if abs(total_delta) < 1e-12:
        return max(nodes, key=lambda n: abs(float(n.get("contribution") or 0.0)))
    same_sign = [
        n
        for n in nodes
        if float(n.get("contribution") or 0.0) * total_delta > 0
    ]
    pool = same_sign or nodes
    return max(pool, key=lambda n: abs(float(n.get("contribution") or 0.0)))


def _safe_pct_change(base_val: float, curr_val: float) -> Optional[float]:
    if abs(base_val) < 1e-12:
        return None
    return round(((curr_val - base_val) / abs(base_val)) * 100.0, 2)


def comparison_periods(question, base=None, current=None, *, inherited=None):
    """Resolve explicit period values without silently substituting the latest two."""
    def normalize(text):
        return re.sub(
            r"(?<!\d)(\d{4})[年/-](\d{1,2})(?:[月/-](\d{1,2})日?|月)?(?!\d)",
            lambda m: f"{m[1]}-{int(m[2]):02d}" + (f"-{int(m[3]):02d}" if m[3] else ""),
            text,
        )
    question = normalize(question)
    base = normalize(base) if base else None
    current = normalize(current) if current else None
    tokens = list(dict.fromkeys(re.findall(r"(?<!\d)\d{4}-\d{2}(?:-\d{2})?(?!\d)", question)))
    if not tokens and inherited and (not base or base == inherited[0]) and (not current or current == inherited[1]):
        return inherited
    if len(tokens) == 2 and len(tokens[0]) == len(tokens[1]):
        first, second = tokens
        if re.search(re.escape(first) + r"\s*(?:相比|对比|比)\s*" + re.escape(second), question):
            return second, first
    if base or current:
        if (base and current and base != current and len(base) == len(current)
                and base in question and current in question
                and (not tokens or set(tokens) == {base, current})):
            return base, current
    elif not tokens:
        return None
    elif len(tokens) == 2 and len(tokens[0]) == len(tokens[1]):
        return tuple(sorted(tokens))
    raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                   message="请指定两个不同且粒度一致的周期，例如 2025-03 相比 2025-02。")


def run_attribution_diagnosis(
    db: Session,
    *,
    context: PlannerContext,
    metric: Dict[str, Any],
    attempt_id: uuid.UUID,
    plan_version_id: Optional[uuid.UUID],
    question: str,
    intent: IntentPacket,
    mysql_runner: MySQLQueryRunner,
    harness: ExecutionHarness,
    scope_filters: Sequence[FilterCondition] = (),
    base_period: Optional[str] = None,
    curr_period: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute bounded LMDI/Shapley recursive fluctuation attribution tree through SqlGuard (AC-65)."""
    settings = get_settings()
    max_depth = max(1, settings.attribution_max_depth)
    max_sqls = max(2, settings.attribution_max_sqls)

    table_id = str(metric["table_id"])
    tbl = context.tables_by_id.get(table_id)
    if tbl is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="归因指标关联的数据表不存在或未启用。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    sa_tbl = _sa_table(tbl, context.dialect)
    time_field = _resolve_time_field(metric, context)
    time_col = sa.column(time_field["physical_name"])
    mandatory_flts = _mandatory_filters(metric, context)
    for flt in scope_filters:
        if flt not in mandatory_flts:
            mandatory_flts.append(flt)
    if any(str(context.allowed_fields_by_id.get(f.field_id, {}).get("table_id")) != table_id
           for f in mandatory_flts):
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="当前归因无法完整应用跨表筛选，请使用指标所在表的字段。")
    if metric.get("aggregation") != "SUM" and metric.get("formula_type") != "RATIO":
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="该指标不适合按加总方式拆解，请确认指标口径。")
    requested = comparison_periods(question, base_period or intent.compare_window,
                                   curr_period or intent.time_window, inherited=intent.inherited_periods)
    if requested and all(re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", x) for x in requested):
        # Use a single bucket for all rows of the same day/month, including timestamps.
        time_col = sa.func.substr(sa.cast(time_col, sa.String), 1, len(requested[0]))
    elif "TIME" in str(time_field.get("data_type")).upper():
        time_col = sa.func.substr(sa.cast(time_col, sa.String), 1, 10)
    skipped_dimensions = set()

    sql_counter = [0]
    param_seq = [0]

    def _exec_guarded(stmt: sa.Select[Any]) -> tuple[List[Dict[str, Any]], str, str]:
        if sql_counter[0] >= max_sqls:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="已达到单轮归因最大 SQL 预算限制。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        sql_counter[0] += 1
        sql_text, params = _compile_sa_stmt(stmt, context.dialect)
        guard_res = validate_sql_candidate(
            sql_text,
            params,
            context,
            max_rows_limit=settings.result_cache_max_rows,
        )
        redacted = redact_sql_for_display(guard_res.safe_sql)
        exec_rec = QueryExecution(
            attempt_id=attempt_id,
            plan_version_id=plan_version_id,
            repair_round=0,
            strategy="S0",
            sql_redacted=redacted,
            bind_params_ciphertext=encrypt_secret(
                json.dumps(guard_res.params, ensure_ascii=False, default=str)
            ),
            status="RUNNING",
        )
        db.add(exec_rec)
        db.flush()
        try:
            out = execute_readonly_sql(
                db,
                context=context,
                attempt_id=attempt_id,
                safe_sql=guard_res.safe_sql,
                params=guard_res.params,
                mysql_runner=mysql_runner,
            )
        except AppError as exc:
            exec_rec.status = "FAILED"
            exec_rec.error_code = exc.code
            exec_rec.error_message = exc.message
            db.flush()
            raise
        exec_rec.status = "SUCCEEDED"
        exec_rec.duration_ms = out.duration_ms
        exec_rec.rows_returned = len(out.rows)
        db.flush()
        return out.rows, redacted, str(exec_rec.id)

    def _apply_filters(
        stmt: sa.Select[Any], extra_filters: Sequence[FilterCondition]
    ) -> sa.Select[Any]:
        for flt in [*mandatory_flts, *extra_filters]:
            fld = context.allowed_fields_by_id.get(flt.field_id)
            if fld:
                stmt = stmt.where(
                    _build_filter_clause(sa.column(fld["physical_name"]), flt, param_seq)
                )
        return stmt

    # Step 1: Discover distinct comparison periods from data
    period_stmt = (
        sa.select(time_col.label("period_val"))
        .select_from(sa_tbl)
        .where(time_col.is_not(None))
        .distinct()
        .order_by(time_col.desc())
        .limit(24)
    )
    if requested:
        period_stmt = period_stmt.where(sa.or_(time_col == requested[0], time_col == requested[1]))
    period_stmt = _apply_filters(period_stmt, [])
    period_rows, _, _ = _exec_guarded(period_stmt)
    norm_to_raw = {_normalize_period_token(row["period_val"]): row["period_val"] for row in period_rows}
    if requested:
        chosen_base, chosen_curr = requested
        missing = [v for v in requested if v not in norm_to_raw]
        if missing:
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                           message=f"当前筛选范围缺少 {'、'.join(missing)} 的数据，请核对周期或筛选条件。")
    elif len(norm_to_raw) >= 2:
        chosen_curr, chosen_base = list(norm_to_raw)[:2]
    else:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="当前范围不足两个统计周期，无法开展波动归因。")

    raw_base_val = norm_to_raw[chosen_base]
    raw_curr_val = norm_to_raw[chosen_curr]

    # Step 2: Determine fields needed for top-level formula & execute period comparison SQL
    formula_type = str(metric.get("formula_type") or "SIMPLE").upper()
    decomp = metric.get("decomposition") if isinstance(metric.get("decomposition"), dict) else None
    factors = list((decomp or {}).get("factors") or [])

    field_ids_needed: List[str] = []
    if metric.get("field_id"):
        field_ids_needed.append(str(metric["field_id"]))
    if decomp and decomp.get("total_field_id"):
        field_ids_needed.append(str(decomp["total_field_id"]))
    for fc in factors:
        for key in ("column_field_id", "numerator_field_id", "denominator_field_id"):
            if fc.get(key):
                field_ids_needed.append(str(fc[key]))

    unique_field_pairs: List[Tuple[str, str]] = []
    seen_fids: set[str] = set()
    for fid in field_ids_needed:
        if str(context.allowed_fields_by_id.get(fid, {}).get("table_id")) != table_id:
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                           message="拆解公式中的字段不可用，请核对指标定义。")
        if fid not in seen_fids:
            seen_fids.add(fid)
            unique_field_pairs.append((fid, str(context.allowed_fields_by_id[fid]["physical_name"])))

    def _query_period_aggregates(
        extra_filters: Sequence[FilterCondition],
        group_dim_field: Optional[Dict[str, Any]] = None,
    ) -> tuple[List[Dict[str, Any]], str, str]:
        cols: List[Any] = []
        if group_dim_field is not None:
            cols.append(sa.column(group_dim_field["physical_name"]).label("dim_val"))
        for _fid, phys in unique_field_pairs:
            c = sa.column(phys)
            cols.append(
                sa.func.coalesce(
                    sa.func.sum(sa.case((time_col == raw_base_val, c), else_=0)), 0
                ).label(f"base_{phys}")
            )
            cols.append(
                sa.func.coalesce(
                    sa.func.sum(sa.case((time_col == raw_curr_val, c), else_=0)), 0
                ).label(f"curr_{phys}")
            )
        if not unique_field_pairs:
            cols.append(
                sa.func.coalesce(
                    sa.func.sum(sa.case((time_col == raw_base_val, 1), else_=0)), 0
                ).label("base___row_cnt")
            )
            cols.append(
                sa.func.coalesce(
                    sa.func.sum(sa.case((time_col == raw_curr_val, 1), else_=0)), 0
                ).label("curr___row_cnt")
            )

        stmt = (
            sa.select(*cols)
            .select_from(sa_tbl)
            .where(sa.or_(time_col == raw_base_val, time_col == raw_curr_val))
        )
        stmt = _apply_filters(stmt, extra_filters)
        if group_dim_field is not None:
            stmt = stmt.group_by(sa.column(group_dim_field["physical_name"])).limit(settings.result_cache_max_rows)
        return _exec_guarded(stmt)

    root_rows, root_sql, root_exec_id = _query_period_aggregates([])
    root_agg = root_rows[0] if root_rows else {}

    base_sums = _aggregate_sum(root_agg, prefix="base", fields_list=unique_field_pairs)
    curr_sums = _aggregate_sum(root_agg, prefix="curr", fields_list=unique_field_pairs)

    def _eval_factor_val(factor: Dict[str, Any], sums: Dict[str, float]) -> float:
        if factor.get("kind") == "column":
            fld = context.allowed_fields_by_id[str(factor["column_field_id"])]
            return float(sums.get(str(fld["physical_name"]), 0.0))
        nf = context.allowed_fields_by_id[str(factor["numerator_field_id"])]
        df = context.allowed_fields_by_id[str(factor["denominator_field_id"])]
        den = float(sums.get(str(df["physical_name"]), 0.0))
        return 0.0 if abs(den) < 1e-12 else float(sums.get(str(nf["physical_name"]), 0.0)) / den

    factor_nodes: List[Dict[str, Any]] = []
    factor_method = "ADDITIVE"
    target_factor_spec: Optional[Dict[str, Any]] = None

    if formula_type == "MULTIPLICATIVE" and len(factors) >= 2:
        total_fid = str((decomp or {}).get("total_field_id") or metric.get("field_id"))
        total_phys = str(context.allowed_fields_by_id[total_fid]["physical_name"])
        root_base = float(base_sums.get(total_phys, 0.0))
        root_curr = float(curr_sums.get(total_phys, 0.0))
        base_factor_vals = {fc["name"]: _eval_factor_val(fc, base_sums) for fc in factors}
        curr_factor_vals = {fc["name"]: _eval_factor_val(fc, curr_sums) for fc in factors}
        contribs, factor_method = decompose_multiplicative_change(base_factor_vals, curr_factor_vals)
        root_delta = root_curr - root_base

        for fc in factors:
            fname = fc["name"]
            c_val = float(contribs.get(fname, 0.0))
            b_val = base_factor_vals[fname]
            cur_val = curr_factor_vals[fname]
            pct = round((c_val / root_delta) * 100.0, 2) if abs(root_delta) >= 1e-12 else 0.0
            factor_nodes.append(
                {
                    "node_id": f"factor_{fname}",
                    "level": 1,
                    "node_type": "factor",
                    "name": fname,
                    "label": fc["label"],
                    "base_value": round(b_val, 6),
                    "curr_value": round(cur_val, 6),
                    "delta": round(cur_val - b_val, 6),
                    "delta_pct": _safe_pct_change(b_val, cur_val),
                    "contribution": round(c_val, 4),
                    "contribution_pct": pct,
                    "is_primary_driver": False,
                    "sql_redacted": root_sql,
                    "execution_id": root_exec_id,
                    "children": [],
                }
            )
        top_factor_node = _pick_top_driver(factor_nodes, root_delta)
        if top_factor_node is not None:
            top_factor_node["is_primary_driver"] = True
            target_factor_spec = next(
                (f for f in factors if f["name"] == top_factor_node["name"]), None
            )
    elif formula_type == "RATIO" and len(factors) == 1:
        rf = factors[0]
        nf = context.allowed_fields_by_id[str(rf["numerator_field_id"])]
        df = context.allowed_fields_by_id[str(rf["denominator_field_id"])]
        bn, bd = base_sums[str(nf["physical_name"])], base_sums[str(df["physical_name"])]
        cn, cd = curr_sums[str(nf["physical_name"])], curr_sums[str(df["physical_name"])]
        if abs(bd) < 1e-12 or abs(cd) < 1e-12:
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                           message="对比周期的分母为零，无法计算比率变化。")
        root_base = bn / bd
        root_curr = 0.0 if abs(cd) < 1e-12 else cn / cd
        root_delta = root_curr - root_base
        contribs, factor_method = decompose_ratio_change(bn, bd, cn, cd)
        target_factor_spec = rf
        for key, lbl, b_v, c_v in (
            ("numerator", nf["display_name"], bn, cn),
            ("denominator", df["display_name"], bd, cd),
        ):
            c_val = contribs[key]
            pct = round((c_val / root_delta) * 100.0, 2) if abs(root_delta) >= 1e-12 else 0.0
            factor_nodes.append(
                {
                    "node_id": f"factor_{key}",
                    "level": 1,
                    "node_type": "factor",
                    "name": key,
                    "label": lbl,
                    "base_value": round(b_v, 4),
                    "curr_value": round(c_v, 4),
                    "delta": round(c_v - b_v, 4),
                    "delta_pct": _safe_pct_change(b_v, c_v),
                    "contribution": round(c_val, 6),
                    "contribution_pct": pct,
                    "is_primary_driver": False,
                    "sql_redacted": root_sql,
                    "execution_id": root_exec_id,
                    "children": [],
                }
            )
        top_factor_node = _pick_top_driver(factor_nodes, root_delta)
        if top_factor_node is not None:
            top_factor_node["is_primary_driver"] = True
    else:
        if unique_field_pairs:
            main_phys = unique_field_pairs[0][1]
            root_base = float(base_sums.get(main_phys, 0.0))
            root_curr = float(curr_sums.get(main_phys, 0.0))
        else:
            root_base = float(root_agg.get("base___row_cnt") or 0.0)
            root_curr = float(root_agg.get("curr___row_cnt") or 0.0)
        root_delta = root_curr - root_base
        if factors:
            target_factor_spec = factors[0]

    if factor_nodes and not math.isclose(
        sum(n["contribution"] for n in factor_nodes), root_delta, rel_tol=1e-5, abs_tol=0.01
    ):
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="各因素的贡献合计与指标变化不一致，请核对拆解公式和筛选口径。")

    # Step 3: Collect candidate orthogonal dimensions
    candidate_dims: List[Dict[str, str]] = []
    for raw_dim in metric.get("attribution_dimensions") or []:
        fid = str(raw_dim.get("field_id") or "")
        field = context.allowed_fields_by_id.get(fid, {})
        if str(field.get("table_id")) == table_id and not field.get("sensitive_risk_reason"):
            candidate_dims.append(
                {
                    "field_id": fid,
                    "label": str(
                        raw_dim.get("label") or context.allowed_fields_by_id[fid]["display_name"]
                    ),
                }
            )
    if not candidate_dims:
        numeric_markers = ("INT", "BIGINT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE")
        for f in context.allowed_fields_by_table.get(table_id, []):
            if str(f["id"]) == str(time_field["id"]) or f.get("sensitive_risk_reason"):
                continue
            if any(m in str(f.get("data_type") or "").upper() for m in numeric_markers):
                continue
            if str(f.get("physical_name") or "").lower().endswith("_id"):
                continue
            candidate_dims.append({"field_id": str(f["id"]), "label": str(f["display_name"])})
            if len(candidate_dims) >= 2:
                break

    max_depth_reached = 1 if factor_nodes else 0

    # Target quantity for dimensional breakdown:
    # - For ratio primary factor (e.g. CVR = ord/uv), measure slice rate impact using denominator share mix.
    # - For column/additive metric, measure slice sum delta directly.
    target_is_ratio = bool(target_factor_spec and target_factor_spec.get("kind") == "ratio")
    if target_is_ratio and target_factor_spec is not None:
        num_phys = str(
            context.allowed_fields_by_id[str(target_factor_spec["numerator_field_id"])]["physical_name"]
        )
        den_phys = str(
            context.allowed_fields_by_id[str(target_factor_spec["denominator_field_id"])]["physical_name"]
        )
    elif unique_field_pairs:
        main_col_fid = (
            str(target_factor_spec["column_field_id"])
            if target_factor_spec and target_factor_spec.get("column_field_id")
            else unique_field_pairs[0][0]
        )
        target_col_phys = str(context.allowed_fields_by_id[main_col_fid]["physical_name"])
    else:
        target_col_phys = "__row_cnt"

    def _drill_dimension(
        *,
        level: int,
        parent_extra_filters: List[FilterCondition],
        used_dim_ids: set[str],
        parent_node_id: str,
        parent_sign_delta: float,
    ) -> List[Dict[str, Any]]:
        nonlocal max_depth_reached
        if level > max_depth or sql_counter[0] >= max_sqls or abs(parent_sign_delta) < 1e-12:
            return []
        avail_dims = [d for d in candidate_dims if d["field_id"] not in used_dim_ids]
        if not avail_dims:
            return []

        best_children: List[Dict[str, Any]] = []
        best_dim: Optional[Dict[str, str]] = None
        best_score = -1.0

        for dim_spec in avail_dims[:3]:
            if sql_counter[0] >= max_sqls:
                break
            dim_fld = context.allowed_fields_by_id[dim_spec["field_id"]]
            rows, dim_sql, dim_exec_id = _query_period_aggregates(
                parent_extra_filters, group_dim_field=dim_fld
            )
            if len(rows) >= settings.result_cache_max_rows:
                skipped_dimensions.add(dim_spec["label"])
                continue
            if not rows:
                continue

            slice_nodes: List[Dict[str, Any]] = []
            if target_is_ratio:
                tot_b_num = sum(float(r.get(f"base_{num_phys}") or 0.0) for r in rows)
                tot_b_den = sum(float(r.get(f"base_{den_phys}") or 0.0) for r in rows)
                tot_c_num = sum(float(r.get(f"curr_{num_phys}") or 0.0) for r in rows)
                tot_c_den = sum(float(r.get(f"curr_{den_phys}") or 0.0) for r in rows)
                parent_b_rate = 0.0 if abs(tot_b_den) < 1e-12 else tot_b_num / tot_b_den
                parent_c_rate = 0.0 if abs(tot_c_den) < 1e-12 else tot_c_num / tot_c_den
                total_effect = 0.0
                computed_slices: List[Tuple[str, float, float, float, float]] = []
                for r in rows:
                    s_name = str(r.get("dim_val") if r.get("dim_val") is not None else "未知")
                    bn = float(r.get(f"base_{num_phys}") or 0.0)
                    bd = float(r.get(f"base_{den_phys}") or 0.0)
                    cn = float(r.get(f"curr_{num_phys}") or 0.0)
                    cd = float(r.get(f"curr_{den_phys}") or 0.0)
                    b_rate = 0.0 if abs(bd) < 1e-12 else bn / bd
                    c_rate = 0.0 if abs(cd) < 1e-12 else cn / cd
                    share_b = 0.0 if abs(tot_b_den) < 1e-12 else bd / tot_b_den
                    share_c = 0.0 if abs(tot_c_den) < 1e-12 else cd / tot_c_den
                    avg_share = 0.5 * (share_b + share_c)
                    rate_effect = avg_share * (c_rate - b_rate)
                    mix_effect = 0.5 * ((b_rate - parent_b_rate) + (c_rate - parent_c_rate)) * (
                        share_c - share_b
                    )
                    eff = rate_effect + mix_effect
                    total_effect += eff
                    computed_slices.append((s_name, b_rate, c_rate, c_rate - b_rate, eff))

                ref_denom = total_effect if abs(total_effect) >= 1e-12 else parent_sign_delta
                for s_name, bv, cv, dv, eff in computed_slices:
                    pct = round((eff / ref_denom) * 100.0, 2) if abs(ref_denom) >= 1e-12 else 0.0
                    slice_nodes.append(
                        {
                            "node_id": f"{parent_node_id}_{dim_spec['field_id']}_{s_name}",
                            "level": level,
                            "node_type": "dimension_slice",
                            "dimension_field_id": dim_spec["field_id"],
                            "dimension_label": dim_spec["label"],
                            "name": s_name,
                            "label": f"{dim_spec['label']} = {s_name}",
                            "base_value": round(bv, 6),
                            "curr_value": round(cv, 6),
                            "delta": round(dv, 6),
                            "delta_pct": _safe_pct_change(bv, cv),
                            "contribution": round(eff, 6),
                            "contribution_pct": pct,
                            "is_primary_driver": False,
                            "sql_redacted": dim_sql,
                            "execution_id": dim_exec_id,
                            "children": [],
                        }
                    )
            else:
                tot_b = sum(float(r.get(f"base_{target_col_phys}") or 0.0) for r in rows)
                tot_c = sum(float(r.get(f"curr_{target_col_phys}") or 0.0) for r in rows)
                tot_d = tot_c - tot_b
                ref_denom = tot_d if abs(tot_d) >= 1e-12 else parent_sign_delta
                for r in rows:
                    s_name = str(r.get("dim_val") if r.get("dim_val") is not None else "未知")
                    bv = float(r.get(f"base_{target_col_phys}") or 0.0)
                    cv = float(r.get(f"curr_{target_col_phys}") or 0.0)
                    dv = cv - bv
                    pct = round((dv / ref_denom) * 100.0, 2) if abs(ref_denom) >= 1e-12 else 0.0
                    slice_nodes.append(
                        {
                            "node_id": f"{parent_node_id}_{dim_spec['field_id']}_{s_name}",
                            "level": level,
                            "node_type": "dimension_slice",
                            "dimension_field_id": dim_spec["field_id"],
                            "dimension_label": dim_spec["label"],
                            "name": s_name,
                            "label": f"{dim_spec['label']} = {s_name}",
                            "base_value": round(bv, 4),
                            "curr_value": round(cv, 4),
                            "delta": round(dv, 4),
                            "delta_pct": _safe_pct_change(bv, cv),
                            "contribution": round(dv, 4),
                            "contribution_pct": pct,
                            "is_primary_driver": False,
                            "sql_redacted": dim_sql,
                            "execution_id": dim_exec_id,
                            "children": [],
                        }
                    )

            slice_nodes.sort(
                key=lambda item: (
                    1 if float(item["contribution"]) * parent_sign_delta > 0 else 0,
                    abs(float(item["contribution"])),
                ),
                reverse=True,
            )
            top_slice = _pick_top_driver(slice_nodes, parent_sign_delta)
            score = abs(float(top_slice["contribution"])) if top_slice else 0.0
            if score > best_score:
                best_score = score
                best_children = slice_nodes[:8]
                best_dim = dim_spec

        if not best_children or best_dim is None:
            return []

        max_depth_reached = max(max_depth_reached, level)
        best_children[0]["is_primary_driver"] = True

        # Recurse on Top-2 anomalous slices up to max_depth
        if level < max_depth and sql_counter[0] < max_sqls:
            next_used = set(used_dim_ids) | {best_dim["field_id"]}
            for child in best_children[:2]:
                if sql_counter[0] >= max_sqls:
                    break
                slice_filter = FilterCondition(
                    field_id=best_dim["field_id"], op="eq", value=child["name"]
                )
                child["children"] = _drill_dimension(
                    level=level + 1,
                    parent_extra_filters=[*parent_extra_filters, slice_filter],
                    used_dim_ids=next_used,
                    parent_node_id=child["node_id"],
                    parent_sign_delta=float(child["delta"]),
                )
        return best_children

    drill_parent_node = (
        next((n for n in factor_nodes if n["is_primary_driver"]), None)
        if factor_nodes
        else None
    )
    drill_sign = (
        float(drill_parent_node["delta"]) if drill_parent_node is not None else root_delta
    )
    drill_children = _drill_dimension(
        level=2 if factor_nodes else 1,
        parent_extra_filters=[],
        used_dim_ids=set(),
        parent_node_id=drill_parent_node["node_id"] if drill_parent_node else "root",
        parent_sign_delta=drill_sign,
    )
    if drill_parent_node is not None:
        drill_parent_node["children"] = drill_children
        root_children = factor_nodes
    else:
        root_children = drill_children

    root_delta_pct = _safe_pct_change(root_base, root_curr)
    root_node = {
        "node_id": "root",
        "level": 0,
        "node_type": "metric",
        "name": str(metric["name"]),
        "label": str(metric["name"]),
        "base_value": round(root_base, 4),
        "curr_value": round(root_curr, 4),
        "delta": round(root_delta, 4),
        "delta_pct": root_delta_pct,
        "contribution": round(root_delta, 4),
        "contribution_pct": 100.0,
        "is_primary_driver": True,
        "sql_redacted": root_sql,
        "execution_id": root_exec_id,
        "children": root_children,
    }

    direction = "上升" if root_delta > 0 else "下降" if root_delta < 0 else "持平"
    summary_parts = [
        f"{chosen_curr} 相比 {chosen_base}，{metric['name']}从 {root_base:,.2f} 变为 {root_curr:,.2f}，"
        + (f"{direction} {abs(root_delta_pct):.2f}%" if root_delta_pct is not None and root_delta else direction)
        + f"（净变化 {root_delta:+,.2f}）。"
    ]
    if drill_parent_node is not None and root_delta:
        top = drill_parent_node
        summary_parts.append(
            f"「{top['label']}」贡献 {top['contribution']:+,.2f}，占净变化的 {top['contribution_pct']}%。"
        )
        if top["contribution_pct"] > 100:
            summary_parts.append("其他因素抵消了部分变化，因此贡献占比超过 100%。")
    if drill_children and root_delta and drill_children[0]["contribution"] * drill_sign > 0:
        summary_parts.append(f"在已分析的分组中，「{drill_children[0]['label']}」对该项变化的同向贡献最大。")
    if skipped_dimensions:
        summary_parts.append("以下维度达到分组上限，未参与比较：" + "、".join(sorted(skipped_dimensions)) + "。")
    if factor_nodes or drill_children:
        summary_parts.append("以上为统计分解，实际业务原因仍需结合业务记录验证。")

    diagnosis_tree = {
        "metric_id": str(metric["id"]),
        "metric_name": str(metric["name"]),
        "formula_type": formula_type,
        "method": factor_method,
        "base_period": chosen_base,
        "curr_period": chosen_curr,
        "sql_count": sql_counter[0],
        "max_depth_reached": max_depth_reached,
        "summary": "".join(summary_parts),
        "root": root_node,
    }

    # Flatten tree drivers into tabular rows for unified QueryResult & export compatibility
    summary_columns = ["层级节点", "类型", "基期值", "本期值", "变化量", "贡献占比(%)"]
    summary_rows: List[Dict[str, Any]] = []

    def _collect_table_rows(node: Dict[str, Any]) -> None:
        summary_rows.append(
            {
                "层级节点": node["label"],
                "类型": "主指标"
                if node["node_type"] == "metric"
                else ("公式因子" if node["node_type"] == "factor" else "维度下钻"),
                "基期值": node["base_value"],
                "本期值": node["curr_value"],
                "变化量": node["delta"],
                "贡献占比(%)": node["contribution_pct"],
            }
        )
        for ch in node.get("children") or []:
            _collect_table_rows(ch)

    _collect_table_rows(root_node)
    harness.diagnosis_tree = diagnosis_tree
    harness.set_node("sql_guard", "SUCCEEDED", "guard_validated")
    harness.set_node("execution", "SUCCEEDED", f"sqls={sql_counter[0]}")
    harness.set_node("attribution", "SUCCEEDED", f"method={factor_method},depth={max_depth_reached}")
    harness.set_node("synthesis", "SUCCEEDED", None)

    return {
        "diagnosis_tree": diagnosis_tree,
        "columns": summary_columns,
        "rows": summary_rows,
        "sql_redacted": root_sql,
        "execution_id": root_exec_id,
    }

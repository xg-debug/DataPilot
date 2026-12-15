from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from sqlalchemy.dialects import mysql, postgresql, sqlite

from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import DatasetTable
from app.modules.query.planner.service import PlannerContext
from app.modules.query.schemas import FilterCondition, ResolvedQueryPlan, SQLCandidate


def _compile_dialect(dialect_name: str):
    if dialect_name == "postgresql":
        return postgresql.dialect(paramstyle="named")
    if dialect_name == "mysql":
        return mysql.dialect(paramstyle="named")
    return sqlite.dialect(paramstyle="named")


def _sa_table(tbl: DatasetTable, dialect_name: str) -> sa.Table:
    if dialect_name == "sqlite":
        return sa.table(tbl.physical_name)
    if dialect_name == "postgresql":
        schema = tbl.physical_schema if tbl.physical_schema not in ("", "public", "main") else None
        return sa.table(tbl.physical_name, schema=schema)
    schema = tbl.physical_schema if tbl.physical_schema not in ("", "main") else None
    return sa.table(tbl.physical_name, schema=schema)


def _format_time_bound(dt_val: datetime, data_type: str, dialect_name: str) -> Any:
    dtype = (data_type or "").upper()
    if "DATE" in dtype and "TIME" not in dtype:
        return dt_val.date().isoformat() if dialect_name == "sqlite" else dt_val.date()
    naive = dt_val.replace(tzinfo=None)
    if dialect_name == "sqlite":
        return naive.strftime("%Y-%m-%d %H:%M:%S")
    if dialect_name == "mysql":
        return naive.strftime("%Y-%m-%d %H:%M:%S")
    return naive


def _resolve_time_bounds(expression: str, tz_name: str) -> Tuple[datetime, datetime]:
    try:
        tz = ZoneInfo(tz_name or "Asia/Shanghai")
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("Asia/Shanghai")

    now_local = datetime.now(timezone.utc).astimezone(tz)
    today_start = datetime.combine(now_local.date(), time.min, tzinfo=tz)

    if expression == "today":
        return today_start, today_start + timedelta(days=1)
    if expression == "yesterday":
        return today_start - timedelta(days=1), today_start
    if expression == "last_7_days":
        return today_start - timedelta(days=6), today_start + timedelta(days=1)
    if expression == "last_30_days":
        return today_start - timedelta(days=29), today_start + timedelta(days=1)
    if expression == "this_week":
        week_start = today_start - timedelta(days=now_local.weekday())
        return week_start, today_start + timedelta(days=1)
    if expression == "this_month":
        month_start = datetime.combine(date(now_local.year, now_local.month, 1), time.min, tzinfo=tz)
        return month_start, today_start + timedelta(days=1)
    if expression == "last_month":
        first_this = date(now_local.year, now_local.month, 1)
        last_prev = first_this - timedelta(days=1)
        prev_start = datetime.combine(date(last_prev.year, last_prev.month, 1), time.min, tzinfo=tz)
        this_start = datetime.combine(first_this, time.min, tzinfo=tz)
        return prev_start, this_start
    if expression == "this_year":
        year_start = datetime.combine(date(now_local.year, 1, 1), time.min, tzinfo=tz)
        return year_start, today_start + timedelta(days=1)

    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", expression.strip())
    if m:
        s_date = date.fromisoformat(m.group(1))
        e_date = date.fromisoformat(m.group(2)) + timedelta(days=1)
        return (
            datetime.combine(s_date, time.min, tzinfo=tz),
            datetime.combine(e_date, time.min, tzinfo=tz),
        )

    return today_start - timedelta(days=29), today_start + timedelta(days=1)


def _build_filter_clause(
    col: sa.ColumnClause[Any],
    flt: FilterCondition,
    param_seq: List[int],
) -> Any:
    def next_bp(val: Any) -> sa.BindParameter[Any]:
        param_seq[0] += 1
        return sa.bindparam(f"p_{param_seq[0]}", value=val)

    op = flt.op
    if op == "eq":
        return col == next_bp(flt.value)
    if op == "neq":
        return col != next_bp(flt.value)
    if op == "gt":
        return col > next_bp(flt.value)
    if op == "gte":
        return col >= next_bp(flt.value)
    if op == "lt":
        return col < next_bp(flt.value)
    if op == "lte":
        return col <= next_bp(flt.value)
    if op == "like":
        val = str(flt.value or "")
        pattern = val if "%" in val else f"%{val}%"
        return col.like(next_bp(pattern))
    if op == "in":
        vals = list(flt.value) if isinstance(flt.value, (list, tuple, set)) else [flt.value]
        if not vals:
            return sa.literal(False)
        return col.in_([next_bp(v) for v in vals])
    if op == "not_in":
        vals = list(flt.value) if isinstance(flt.value, (list, tuple, set)) else [flt.value]
        if not vals:
            return sa.literal(True)
        return sa.not_(col.in_([next_bp(v) for v in vals]))
    if op == "is_null":
        return col.is_(None)
    if op == "is_not_null":
        return col.is_not(None)
    raise AppError(
        code=ErrorCode.VALIDATION_ERROR,
        message=f"不支持的过滤操作符: {op}",
        status_code=422,
    )


def _calculate(stmt, spec):
    # Keep all rows through the aggregation and window. Apply focus and LIMIT last.
    base = stmt.order_by(None).subquery("group_values")
    dims = list(base.c)[:-1]
    key, value = dims[-1], list(base.c)[-1]
    if spec.operation == "rank":
        expr = sa.func.rank().over(partition_by=dims[:-1] or None, order_by=value.desc())
    elif spec.operation == "share":
        expr = sa.type_coerce(value, sa.Numeric) * 100.0 / sa.func.nullif(sa.func.sum(value).over(), 0)
    elif spec.operation == "cumulative":
        expr = sa.func.sum(value).over(order_by=key, rows=(None,0))
    else:
        expr = None
    if expr is not None:
        result = sa.select(base, expr.label(spec.output)).subquery("calculated")
    else:
        result = base
    stmt = sa.select(result)
    if spec.focus is not None:
        stmt = stmt.where(result.c[key.name] == sa.bindparam("focus_value", spec.focus))
    if spec.top_n:
        stmt = stmt.where(result.c[spec.output] <= sa.bindparam("top_n",spec.top_n))
    order = [result.c[d.name] for d in dims[:-1]]
    if spec.operation == "rank":
        order.append(result.c[spec.output])
    elif spec.operation in ("group","share"):
        order.append(result.c[value.name].desc())
    return stmt.order_by(*order,result.c[key.name])


class S0Compiler:
    """Deterministic SQLAlchemy Core compiler for semantic ResolvedQueryPlan."""

    @staticmethod
    def supports(
        plan: ResolvedQueryPlan,
        context: PlannerContext,
        *,
        needs_freeform_s1: bool = False,
    ) -> bool:
        if needs_freeform_s1:
            return False
        if plan.base_table_id not in context.tables_by_id:
            return False

        all_metrics = {**context.metrics_by_id, **context.temporary_metrics}
        involved_tables = {plan.base_table_id}

        for mr in plan.metric_refs:
            m = all_metrics.get(mr.metric_id)
            if m is None or str(m["table_id"]) not in context.tables_by_id:
                return False
            involved_tables.add(str(m["table_id"]))
            if m.get("field_id") and str(m["field_id"]) not in context.allowed_fields_by_id:
                return False

        for dim in plan.dimensions:
            f = context.allowed_fields_by_id.get(dim.field_id)
            if f is None:
                return False
            involved_tables.add(str(f["table_id"]))

        for flt in plan.filters:
            f = context.allowed_fields_by_id.get(flt.field_id)
            if f is None:
                return False
            involved_tables.add(str(f["table_id"]))

        if plan.time_range:
            f = context.allowed_fields_by_id.get(plan.time_range.field_id)
            if f is None:
                return False
            involved_tables.add(str(f["table_id"]))

        joined_tables = {plan.base_table_id}
        for rel_id in plan.join_relation_ids:
            rel = context.relations_by_id.get(rel_id)
            if rel is None or not rel.get("join_keys"):
                return False
            card = str(rel.get("cardinality") or "").upper()
            lt = str(rel["left_table_id"])
            rt = str(rel["right_table_id"])
            # Prevent 1:N / N:M fanout inflation on additive SUM/AVG metrics in S0 (SDD §5.3)
            if card == "N:M":
                return False
            for mr in plan.metric_refs:
                m = all_metrics.get(mr.metric_id)
                if m is None:
                    continue
                agg = str(m.get("aggregation") or "").upper()
                m_tid = str(m["table_id"])
                if agg in {"SUM", "AVG"} and (
                    (card == "1:N" and m_tid == lt) or (card == "N:1" and m_tid == rt)
                ):
                    return False
            joined_tables.add(lt)
            joined_tables.add(rt)

        return involved_tables.issubset(joined_tables)

    @staticmethod
    def compile_sql(plan: ResolvedQueryPlan, context: PlannerContext) -> SQLCandidate:
        dialect_name = context.dialect
        all_metrics = {**context.metrics_by_id, **context.temporary_metrics}
        sa_tables: Dict[str, sa.Table] = {
            tid: _sa_table(tbl, dialect_name) for tid, tbl in context.tables_by_id.items()
        }

        # Populate columns dynamically on each referenced sa.table proxy
        for fld in context.allowed_fields_by_id.values():
            t = sa_tables.get(str(fld["table_id"]))
            if t is not None and str(fld["physical_name"]) not in t.c:
                t.append_column(sa.Column(str(fld["physical_name"]), sa.Text()))

        base_sa = sa_tables[plan.base_table_id]
        from_clause: Any = base_sa
        joined_set = {plan.base_table_id}
        referenced_table_names: List[str] = [context.tables_by_id[plan.base_table_id].physical_name]
        referenced_field_names: List[str] = []

        for rel_id in plan.join_relation_ids:
            rel = context.relations_by_id[rel_id]
            lt = str(rel["left_table_id"])
            rt = str(rel["right_table_id"])
            if lt in joined_set and rt not in joined_set:
                target_id = rt
            elif rt in joined_set and lt not in joined_set:
                target_id = lt
            else:
                continue
            target_tbl = context.tables_by_id[target_id]
            target_sa = sa_tables[target_id]
            on_clauses = []
            for jk in rel["join_keys"]:
                lf = context.allowed_fields_by_id[str(jk["left_field_id"])]
                rf = context.allowed_fields_by_id[str(jk["right_field_id"])]
                on_clauses.append(
                    sa_tables[str(lf["table_id"])].c[str(lf["physical_name"])]
                    == sa_tables[str(rf["table_id"])].c[str(rf["physical_name"])]
                )
            join_type = str(rel.get("join_type") or "LEFT").upper()
            is_outer = join_type != "INNER"
            from_clause = sa.join(from_clause, target_sa, sa.and_(*on_clauses), isouter=is_outer)
            joined_set.add(target_id)
            referenced_table_names.append(target_tbl.physical_name)

        select_cols: List[Any] = []
        group_by_cols: List[Any] = []
        alias_exprs: Dict[str, Any] = {}
        param_seq = [0]

        for dim in plan.dimensions:
            fld = context.allowed_fields_by_id[dim.field_id]
            col = sa_tables[str(fld["table_id"])].c[str(fld["physical_name"])]
            alias = dim.alias or str(fld["display_name"] or fld["physical_name"])
            select_cols.append(col.label(alias))
            group_by_cols.append(col)
            alias_exprs[alias] = col
            referenced_field_names.append(str(fld["physical_name"]))

        if plan.metric_refs:
            for mr in plan.metric_refs:
                m = all_metrics[mr.metric_id]
                agg = str(m.get("aggregation") or "COUNT").upper()
                alias = mr.alias or str(m["name"])
                m_field_id = str(m["field_id"]) if m.get("field_id") else None

                # Metric-level static filters
                m_filter_clauses = []
                for mf in m.get("filters") or []:
                    mf_cond = FilterCondition(
                        field_id=str(mf["field_id"]),
                        op=mf["op"],
                        value=mf.get("value"),
                    )
                    mf_fld = context.allowed_fields_by_id[mf_cond.field_id]
                    mf_col = sa_tables[str(mf_fld["table_id"])].c[str(mf_fld["physical_name"])]
                    m_filter_clauses.append(_build_filter_clause(mf_col, mf_cond, param_seq))
                    referenced_field_names.append(str(mf_fld["physical_name"]))

                if m_field_id:
                    target_fld = context.allowed_fields_by_id[m_field_id]
                    target_col: Any = sa_tables[str(target_fld["table_id"])].c[
                        str(target_fld["physical_name"])
                    ]
                    referenced_field_names.append(str(target_fld["physical_name"]))
                else:
                    target_col = sa.literal(1)

                if m_filter_clauses:
                    target_col = sa.case((sa.and_(*m_filter_clauses), target_col), else_=None)

                if agg == "COUNT":
                    expr = sa.func.count(target_col) if (m_field_id or m_filter_clauses) else sa.func.count()
                elif agg == "COUNT_DISTINCT":
                    expr = sa.func.count(sa.distinct(target_col))
                elif agg == "SUM":
                    expr = sa.func.sum(target_col)
                elif agg == "AVG":
                    expr = sa.func.avg(target_col)
                elif agg == "MAX":
                    expr = sa.func.max(target_col)
                elif agg == "MIN":
                    expr = sa.func.min(target_col)
                else:
                    raise AppError(
                        code=ErrorCode.VALIDATION_ERROR,
                        message=f"不支持的聚合类型: {agg}",
                        status_code=422,
                    )

                labeled = expr.label(alias)
                select_cols.append(labeled)
                alias_exprs[alias] = labeled
                alias_exprs[mr.metric_id] = labeled
        elif plan.dimensions:
            cnt = sa.func.count().label("record_count")
            select_cols.append(cnt)
            alias_exprs["record_count"] = cnt
        else:
            # Detail query: explicitly select ONLY allowed fields on base table (never SELECT * if forbidden fields exist!)
            base_fields = context.allowed_fields_by_table.get(plan.base_table_id, [])
            for fld in base_fields:
                col = base_sa.c[str(fld["physical_name"])]
                select_cols.append(col)
                alias_exprs[str(fld["physical_name"])] = col
                alias_exprs[str(fld["display_name"])] = col
                referenced_field_names.append(str(fld["physical_name"]))

        where_clauses: List[Any] = []
        for flt in plan.filters:
            fld = context.allowed_fields_by_id[flt.field_id]
            col = sa_tables[str(fld["table_id"])].c[str(fld["physical_name"])]
            where_clauses.append(_build_filter_clause(col, flt, param_seq))
            referenced_field_names.append(str(fld["physical_name"]))

        if plan.time_range:
            tf = context.allowed_fields_by_id[plan.time_range.field_id]
            tcol = sa_tables[str(tf["table_id"])].c[str(tf["physical_name"])]
            start_dt, end_dt = _resolve_time_bounds(
                plan.time_range.expression, plan.time_range.timezone
            )
            param_seq[0] += 1
            p_start = sa.bindparam(
                f"p_{param_seq[0]}",
                value=_format_time_bound(start_dt, str(tf.get("data_type") or ""), dialect_name),
            )
            param_seq[0] += 1
            p_end = sa.bindparam(
                f"p_{param_seq[0]}",
                value=_format_time_bound(end_dt, str(tf.get("data_type") or ""), dialect_name),
            )
            where_clauses.append(tcol >= p_start)
            where_clauses.append(tcol < p_end)
            referenced_field_names.append(str(tf["physical_name"]))

        stmt = sa.select(*select_cols).select_from(from_clause)
        if where_clauses:
            stmt = stmt.where(sa.and_(*where_clauses))
        if group_by_cols:
            stmt = stmt.group_by(*group_by_cols)

        order_clauses: List[Any] = []
        for ob in plan.order_by:
            target_expr = alias_exprs.get(ob.target)
            if target_expr is not None:
                order_clauses.append(
                    sa.desc(sa.literal_column(f'"{ob.target}"') if dialect_name != "mysql" else sa.literal_column(f"`{ob.target}`"))
                    if ob.direction == "desc"
                    else sa.asc(sa.literal_column(f'"{ob.target}"') if dialect_name != "mysql" else sa.literal_column(f"`{ob.target}`"))
                )
        if order_clauses:
            stmt = stmt.order_by(*order_clauses)

        if plan.calculation:
            stmt = _calculate(stmt, plan.calculation)
        compiled = stmt.compile(dialect=_compile_dialect(dialect_name))
        limit_val = max(1, min(int(plan.limit or 200), 10000))
        sql_str = f"{compiled}\nLIMIT {limit_val}"
        params = dict(compiled.params or {})

        return SQLCandidate(
            sql=sql_str,
            params=params,
            strategy="S0",
            dialect=dialect_name,  # type: ignore[arg-type]
            plan_version=plan.plan_version,
            referenced_metric_ids=[mr.metric_id for mr in plan.metric_refs],
            referenced_tables=list(dict.fromkeys(referenced_table_names)),
            referenced_fields=list(dict.fromkeys(referenced_field_names)),
            confidence=1.0,
        )

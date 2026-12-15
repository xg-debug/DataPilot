"""Catch executable but inconsistent model queries before running them."""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.core.errors import AppError, ErrorCode


def mismatch(reason, *, table=None, tool="get_table_schema"):
    raise AppError(
        code=ErrorCode.SQL_GENERATION_FAILED,
        message=reason,
        status_code=422,
        details={"evidence_table": table, "evidence_tool": tool},
    )


def conjuncts(node):
    if isinstance(node, exp.Paren):
        yield from conjuncts(node.this)
    elif isinstance(node, exp.And):
        yield from conjuncts(node.left)
        yield from conjuncts(node.right)
    elif node:
        yield node


def validate_windows(scope, tables, ctx, shape):
    """Check the input grain of windows reading governed additive measures."""
    query = scope.expression
    if not isinstance(query, exp.Select):
        return
    additive = set()
    for metric in ctx.metrics_by_id.values():
        field = ctx.allowed_fields_by_id.get(str(metric.get("field_id")))
        if field and metric.get("aggregation") == "SUM":
            additive.add((str(field["table_id"]), field["physical_name"].lower()))
    for window in query.find_all(exp.Window):
        if window.find_ancestor(exp.Select) is not query:
            continue
        for col in window.find_all(exp.Column):
            tid = (
                tables.get(col.table.lower())
                if col.table
                else next(iter(tables.values()))
                if len(tables) == 1
                else None
            )
            if (tid, col.name.lower()) not in additive:
                continue
            # SUM(x) OVER is a window over input rows. SUM(SUM(x)) OVER first aggregates x.
            agg = col.find_ancestor(exp.AggFunc)
            if agg is not None and agg is not window.this:
                continue
            if query.args.get("group") or shape != "detail":
                mismatch(
                    "窗口直接读取已确认的可加指标明细。先在子查询按目标粒度分组求和，"
                    "再在外层按汇总值排名或累计。占比使用汇总值除以全部组的汇总和，"
                    "百分数乘以100；排名截取和目标组筛选放到窗口计算之后。",
                    table=tid,
                )


def check_model_query(root, ctx, params, shape):
    if not root.find(exp.Table):
        mismatch("未引用数据集中的表，请查询授权数据。")
    if shape == "grouped" and not root.find(exp.Group) and not root.find(exp.Window):
        mismatch("缺少分组或窗口统计，请核对输出粒度。")
    # A single requested value may carry its group label. Check cardinality after execution.
    for placeholder in root.find_all(exp.Placeholder):
        if placeholder.name not in params:
            mismatch("缺少绑定参数，请核对参数名称。")
    ids = {t.physical_name.lower(): tid for tid, t in ctx.tables_by_id.items()}
    for scope in traverse_scope(root):
        tables = {
            alias.lower(): ids[src.name.lower()]
            for alias, src in scope.sources.items()
            if isinstance(src, exp.Table) and src.name.lower() in ids
        }
        if not tables:
            continue
        validate_windows(scope, tables, ctx, shape)
        for column in scope.columns:
            tid = tables.get(column.table.lower())
            if not tid and not column.table and len(scope.sources) == 1:
                tid = next(iter(tables.values()))
            if not tid or column.is_star or not column.name:
                continue
            if column.name.lower() not in {
                f["physical_name"].lower() for f in ctx.allowed_fields_by_table.get(tid, [])
            }:
                mismatch("字段不在对应表的授权结构中，请核对物理字段及别名。", table=tid)
        for rule in ctx.rules:
            tid = str(rule["table_id"])
            if tid not in tables.values():
                continue
            where = scope.expression.args.get("where")
            for flt in rule.get("filter_spec") or []:
                if flt.get("op") != "eq":
                    continue
                field = ctx.allowed_fields_by_id.get(str(flt["field_id"]))
                if not field:
                    mismatch("表级口径字段不可用。")
                for alias, table_id in tables.items():
                    if tid != table_id:
                        continue
                    for eq in conjuncts(where.this if where else None):
                        if not isinstance(eq, exp.EQ) or not isinstance(eq.left, exp.Column):
                            continue
                        col, val = eq.left, eq.right
                        if (
                            col.name.lower() != field["physical_name"].lower()
                            or (col.table.lower() or alias) != alias
                        ):
                            continue
                        if isinstance(val, exp.Placeholder):
                            value = params.get(val.name)
                        elif isinstance(val, exp.Literal):
                            value = val.this
                        else:
                            continue
                        if str(value) == str(flt["value"]):
                            break
                    else:
                        mismatch("缺少已确认的表级筛选条件，请核对口径。", table=tid)

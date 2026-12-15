"""Visible evidence comes from the executed plan. Do not infer facts from a model's plan hints."""

from __future__ import annotations

AGG = {
    "SUM": "求和",
    "AVG": "平均值",
    "COUNT": "计数",
    "COUNT_DISTINCT": "去重计数",
    "MIN": "最小值",
    "MAX": "最大值",
}
OP = {
    "eq": "等于",
    "neq": "不等于",
    "gt": "大于",
    "gte": "不小于",
    "lt": "小于",
    "lte": "不大于",
    "in": "属于",
    "not_in": "不属于",
    "is_null": "为空",
    "is_not_null": "不为空",
    "like": "匹配",
}


def describe(outcome, *, compiled, processed, limit, repairs, evidence, source_table_ids=(), relation_ids=()):
    ctx, plan = outcome.context, outcome.plan
    facts = [{"label": "数据集", "value": ctx.dataset.name}]

    def add(label, value):
        if value is not None and value != "":
            facts.append({"label": label, "value": str(value)})

    def name(fid):
        field = ctx.allowed_fields_by_id.get(str(fid))
        if field and not field.get("sensitive_risk_reason"):
            return field["display_name"]
        return "受限字段"

    def filter_text(fid, op, value):
        label = name(fid)
        if label == "受限字段":
            return "已应用受限字段筛选"
        return f"{label} {OP.get(op, '筛选')} {value if value is not None else ''}".strip()

    if compiled:
        tables = {plan.base_table_id}
        for rid in plan.join_relation_ids:
            rel = ctx.relations_by_id[rid]
            tables.update([str(rel["left_table_id"]), str(rel["right_table_id"])])
        add("来源表", "、".join(ctx.tables_by_id[tid].display_name for tid in sorted(tables)))
        add("分组", "、".join(name(d.field_id) for d in plan.dimensions))
        for ref in plan.metric_refs:
            metric = ctx.metrics_by_id.get(ref.metric_id) or ctx.temporary_metrics.get(
                ref.metric_id
            )
            if metric:
                field = name(metric["field_id"]) if metric.get("field_id") else "记录"
                add("指标", f"{metric['name']} · 对{field}{AGG.get(metric['aggregation'], '汇总')}")
                for flt in metric.get("filters") or []:
                    add(
                        "指标范围",
                        filter_text(flt["field_id"], flt["op"], flt.get("value")),
                    )
        if not plan.metric_refs and plan.dimensions:
            add("指标", "每组记录条数，未按用户或订单去重")
        for flt in plan.filters:
            add(
                "筛选",
                filter_text(flt.field_id, flt.op, flt.value),
            )
        if plan.time_range:
            from app.modules.query.generators.s0_compiler import _resolve_time_bounds

            start, end = _resolve_time_bounds(plan.time_range.expression, plan.time_range.timezone)
            add(
                "时间范围",
                f"{name(plan.time_range.field_id)} 从 {start.date()} 至 {end.date()}（不含结束日）",
            )
        spec = plan.calculation
        if spec:
            add(
                "计算方式",
                {
                    "rank": "分组汇总后降序排名，并列时保留相同名次",
                    "share": "分组汇总值 ÷ 筛选范围内全部组的合计 × 100%，合计为零时不计算",
                    "cumulative": "先按时间汇总，再从统计范围起点逐期累加",
                    "group": "先按所选维度汇总，再展示结果",
                }[spec.operation],
            )
            if spec.top_n:
                add("名次范围", f"前 {spec.top_n} 名（含并列）")
            if spec.focus is not None:
                add("计算后查看", spec.focus)
    else:
        add("来源表", "、".join(ctx.tables_by_id[tid].display_name for tid in source_table_ids))
        add("计算方式", "可在执行追踪中核对查询语句。")
    for rid in relation_ids:
        relation = ctx.relations_by_id[rid]
        left = ctx.tables_by_id[str(relation["left_table_id"])].display_name
        right = ctx.tables_by_id[str(relation["right_table_id"])].display_name
        keys = " 且 ".join(
            f"{left}.{name(k['left_field_id'])} = {right}.{name(k['right_field_id'])}"
            for k in relation["join_keys"]
        )
        direction = {"1:N": "一对多", "N:1": "多对一", "1:1": "一对一", "N:M": "多对多"}
        add("关联依据", f"{keys}（{direction.get(relation.get('cardinality'), '已确认')}）")
    n = processed["row_count"]
    add("结果范围", f"返回 {n} 行，预览 {len(processed['preview_rows'])} 行")
    if repairs:
        add("重新计算", f"经 {repairs} 次修正后返回")
    for item in evidence.get("additional_queries", []):
        add(
            "补充统计",
            name(item["field_id"])
            + ("（仅计入文字解读）" if item["status"] == "ok" else "（未完成）"),
        )
    return {
        "facts": facts,
        "truncated": n >= limit,
        "preview_only": n > len(processed["preview_rows"]),
    }


def mentioned_groups(rows, key, question):
    """Match literal group labels for presentation only, never change the query."""
    import re

    matches = []
    for row in rows:
        value = row.get(key)
        if value is None or not str(value).strip() or len(str(value)) > len(question):
            continue
        pattern = r"(?<![a-zA-Z0-9_])" + re.escape(str(value)) + r"(?![a-zA-Z0-9_])"
        if re.search(pattern, question, re.IGNORECASE):
            matches.append(row)
    return matches


def calculation_summary(plan, rows, question=""):

    spec = plan.calculation
    if not rows:
        return "当前范围没有匹配的分组。可查看计算依据，调整筛选或名次范围。"

    def number(value):
        if value is None:
            return "无可用数值"
        if isinstance(value, (int, float)):
            if 0 < abs(value) < 0.005:
                return f"{value:.4g}"
            return f"{value:,.2f}".rstrip("0").rstrip(".")
        return str(value)

    # Select only an explicit, unique dimension value in the returned data.
    # This affects presentation only, never filters, ranking, or the denominator.
    if len(rows) > 1:
        matches = mentioned_groups(rows, plan.dimensions[-1].alias, question)
        if len(matches) == 1:
            rows = matches
        else:
            return f"共返回 {len(rows)} 个分组。展开统计结果可查看各组的{spec.metric}。"
    row = rows[-1]
    key = " · ".join(
        str(row[d.alias]) if row[d.alias] is not None else "未填写" for d in plan.dimensions
    )
    value = number(row[spec.metric])
    derived = row.get(spec.output)
    line = f"{key} 的{spec.metric}为 {value}"
    if spec.operation == "share":
        line += (
            f"，占统计范围内总额的 {number(derived)}%" if derived is not None else "，占比无法计算"
        )
    elif spec.operation == "rank":
        line += f"，排名第 {derived}"
    elif spec.operation == "cumulative":
        line += f"，截至该期累计 {number(derived)}"
    return line + "。"

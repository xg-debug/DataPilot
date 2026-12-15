"""Bind a model-selected calculation to one approved metric and non-duplicating dimensions."""

from app.core.errors import AppError, ErrorCode
from app.modules.query.planner.paths import paths_from, unique_path
from app.modules.query.schemas import DimensionRef, MetricRef


def invalid(message):
    raise AppError(code=ErrorCode.VALIDATION_ERROR, message=message, status_code=422)


def bind_calculation(ctx, spec):
    metrics = [
        (mid, m)
        for mid, m in ctx.metrics_by_id.items()
        if m["name"].casefold() == spec.metric.casefold() and m["aggregation"] == "SUM"
    ]
    if len(metrics) > 1:
        # Identical definitions can come from duplicate imports. Never guess between scopes.
        first = metrics[0][1]
        if all(
            all(
                m.get(k) == first.get(k)
                for k in (
                    "field_id",
                    "table_id",
                    "filters",
                    "formula_type",
                    "default_time_field_id",
                )
            )
            for _, m in metrics[1:]
        ):
            metrics = metrics[:1]
    if len(metrics) != 1:
        invalid("请确认要汇总的已启用指标。")
    mid, metric = metrics[0]
    table = str(metric["table_id"])
    if str(metric.get("field_id")) not in ctx.allowed_fields_by_id:
        invalid("该指标的字段不可用，请确认指标定义。")
    if spec.operation != "rank" and (spec.top_n or spec.partition):
        invalid("分区和名次范围只适用于排名，请确认计算方式。")
    parents = paths_from(table, ctx.relations_by_id)
    reachable = set()
    for target in parents:
        path = unique_path(table, target, parents)
        if not path:
            continue
        current = table
        for rid in path:
            rel = ctx.relations_by_id[rid]
            left, right = str(rel["left_table_id"]), str(rel["right_table_id"])
            if current == left and rel["cardinality"] in {"N:1", "1:1"}:
                current = right
            elif current == right and rel["cardinality"] in {"1:N", "1:1"}:
                current = left
            else:
                break
        else:
            reachable.add(target)
    dims = []
    for name in [spec.partition, spec.dimension]:
        if not name:
            continue
        fields = [
            (fid, f)
            for fid, f in ctx.allowed_fields_by_id.items()
            if not f.get("sensitive_risk_reason")
            and name.casefold() in {f["physical_name"].casefold(), f["display_name"].casefold()}
        ]
        direct = [(fid, f) for fid, f in fields if str(f["table_id"]) == table]
        matches = direct or [(fid, f) for fid, f in fields if str(f["table_id"]) in reachable]
        if len(matches) != 1:
            invalid("无法唯一确定分组字段或关联可能重复计数，请确认表关系和分组口径。")
        fid, field = matches[0]
        dims.append(DimensionRef(field_id=fid, alias=field["physical_name"]))
    spec.metric = metric["name"]
    spec.output = spec.output or {
        "rank": "rank_no",
        "share": "share_pct",
        "cumulative": "cumulative_value",
    }.get(spec.operation)
    aliases = [d.alias.casefold() for d in dims] + [metric["name"].casefold()]
    if spec.output:
        aliases.append(spec.output.casefold())
    if len(set(aliases)) != len(aliases):
        invalid("分组字段、指标或输出名称有重复，请调整后重试。")
    return table, [MetricRef(metric_id=mid, alias=metric["name"])], dims

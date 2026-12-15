"""Evidence-bound conversational answers. No SQL generation or raw record prompts."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from statistics import quantiles

import httpx
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.datasets.models import DatasetField
from app.modules.query.chat.evidence import mentioned_groups
from app.modules.query.chat.prompts import ANALYSIS
from app.modules.query.models import QueryResult


def answer(dataset, kind, text, **extra):
    return dict(
        kind=kind,
        text=text,
        schema_revision=dataset.schema_revision,
        semantic_revision=dataset.semantic_revision,
        **extra,
    )


def visible_answer(turn, dataset):
    value = turn.answer_json
    if not value:
        return None
    if (
        not dataset
        or dataset.status != "AVAILABLE"
        or value["schema_revision"] != dataset.schema_revision
        or value["semantic_revision"] != dataset.semantic_revision
    ):
        return {"kind": "stale", "text": "数据集或字段口径已变化，请重新提问。"}
    return value


def _quality(db, ctx, fields):
    ids = {f["id"] for f in fields}
    stats = db.scalars(
        select(DatasetField).where(
            DatasetField.table_id.in_([t.id for t in ctx.tables_by_id.values()]),
            DatasetField.is_query_allowed.is_(True),
            DatasetField.is_active.is_(True),
            DatasetField.metadata_json.is_not(None),
        )
    ).all()
    notes = []
    for field in stats:
        p = field.metadata_json
        if str(field.id) not in ids or not p or not p.get("size"):
            continue
        span = "，日期范围 " + " 至 ".join(p["range"]) if p.get("range") else ""
        notes.append(
            (
                p["missing"] / p["size"],
                (
                    f"{field.display_name}（前 {p['size']} 行）"
                    f"缺失 {p['missing']} 行，非空值有 {p['unique']} 种{span}。"
                ),
            )
        )
    return "\n".join(text for _, text in sorted(notes, reverse=True)[:5])


def _interpret(
    ctx,
    question,
    rows,
    schema,
    limited,
    dimensions,
    additive,
    client,
    harness,
    exploration=None,
    suggestions=None,
):
    """Keep raw labels and numbers in the local evidence. Ask only for qualitative interpretation."""
    text = summarize(rows, schema, limited, dimensions=dimensions, additive=additive)
    if not rows or not hasattr(client, "complete_json"):
        return text
    fields = {
        f["display_name"]
        for f in ctx.allowed_fields_by_id.values()
        if not f.get("sensitive_risk_reason")
    }
    labels = [name for name in dimensions if name in fields]
    # Strip all row labels before deriving evidence for the model.
    safe_keys = {"record_count", *(m["name"] for m in ctx.metrics_by_id.values())}
    measures = [
        c
        for c in schema
        if c["name"] in safe_keys and c["name"] not in dimensions and c["type"] == "number"
    ]
    signals = []
    for col in measures[:3]:
        name = col["name"]
        values = [r.get(name) for r in rows]
        if not all(type(v) in (float, int) and math.isfinite(v) for v in values):
            continue
        signal = {"measure": name, "groups": len(values), "min": min(values), "max": max(values)}
        total = sum(values)
        if name in additive and min(values) >= 0 and total > 0:
            signal["largest_share_in_result"] = round(max(values) / total, 4)
        signals.append(signal)
    if not signals and not dimensions:
        # For details send distribution shape only, never individual values or identifiers.
        for col in schema:
            name = col["name"]
            if (
                name not in fields
                or col["type"] != "number"
                or re.search(r"id$|编号|编码|^cat\d*$|手机号|电话|年份", name, re.IGNORECASE)
            ):
                continue
            values = [
                r[name]
                for r in rows
                if type(r.get(name)) in (int, float) and math.isfinite(r[name])
            ]
            if len(values) < 5:
                continue
            signals.append(
                {
                    "field": name,
                    "non_null": len(values),
                    "distinct": len(set(values)),
                    "most_frequent_share": round(
                        Counter(values).most_common(1)[0][1] / len(values), 4
                    ),
                }
            )
            if len(signals) == 3:
                break
    if not signals:
        return text
    try:
        payload = {
            "question": question,
            "dimensions": labels,
            "limited": limited,
            "evidence": signals,
            "additional": [],
        }
        while True:
            payload["available_groups"] = (
                list(exploration.options) if exploration and exploration.remaining else []
            )
            reply = client.complete_json(
                tier="strong",
                system_prompt=ANALYSIS,
                user_prompt=json.dumps(payload, ensure_ascii=False),
            )
            harness.record_model_usage(reply.get("usage"))
            parsed = reply.get("parsed") or {}
            name = parsed.get("next_group")
            if not isinstance(name, str) or name not in payload["available_groups"]:
                break
            result = exploration.fetch(name)
            if not result:
                text += "\n补充统计未完成，以上结论仅依据已返回的数据。"
                return text
            extra, columns, cut = result
            extra_text = summarize(
                extra, columns, cut, dimensions=[name], additive=["record_count"]
            )
            text += "\n" + extra_text
            counts = [r["record_count"] for r in extra]
            payload["additional"].append(
                {
                    "dimension": name,
                    "limited": cut,
                    "groups": len(counts),
                    "largest_share_in_result": round(max(counts) / sum(counts), 4)
                    if counts
                    else None,
                }
            )
        interpretation = parsed.get("interpretation")
        if (
            isinstance(interpretation, str)
            and 0 < len(interpretation.strip()) <= 240
            and not re.search(r"\d|https?://|[<>{}]", interpretation)
        ):
            text = interpretation.strip() + "\n" + text
        check = parsed.get("check")
        if isinstance(check, str) and re.fullmatch(r"[^0-9。！？?!<>{}\n:/]{5,120}[？?]", check):
            if suggestions is not None:
                suggestions.append(check)
            else:
                text += "\n建议验证：" + check
    except (
        AppError,
        httpx.HTTPError,
        RuntimeError,
        TimeoutError,
        ValueError,
        TypeError,
        AttributeError,
    ):
        pass
    return text


def explain(db, ctx, kind, question, previous, client, harness):
    ds = ctx.dataset
    fields = [f for f in ctx.allowed_fields_by_id.values() if not f.get("sensitive_risk_reason")]
    names = [f["display_name"] for f in fields]
    if kind == "clarify":
        return answer(
            ds, kind, "请说明想分析的对象或范围，例如要解读上次结果，还是探索整个数据集？"
        )
    if kind == "interpret":
        old = visible_answer(previous, ds) if previous else None
        result = (
            db.scalar(
                select(QueryResult).where(
                    QueryResult.turn_id == previous.id,
                    QueryResult.owner_id == ds.owner_id,
                    QueryResult.dataset_id == ds.id,
                    QueryResult.session_id == previous.session_id,
                )
            )
            if previous
            else None
        )
        if (
            not old
            or old["kind"] == "stale"
            or not result
            or (
                result.expires_at
                and result.expires_at.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
            )
        ):
            return answer(ds, kind, "没有可解读的有效结果，请先查询当前数据集。")
        text = _interpret(
            ctx,
            question,
            result.preview_rows_json,
            result.schema_json,
            old.get("limited", True),
            old.get("dimensions", ()),
            old.get("additive", ()),
            client,
            harness,
        )
        if old["kind"] == "analysis":
            text = old["text"] + "\n" + text
        return answer(ds, kind, text, source_turn_id=str(previous.id))
    if not fields:
        return answer(ds, kind, "当前没有可用于说明的字段，请先确认字段权限。")
    if kind == "definition":
        matches = [
            f
            for f in fields
            if any(
                re.search(
                    r"(?<![a-z0-9_])" + re.escape(token.lower()) + r"(?![a-z0-9_])",
                    question.lower(),
                )
                for token in (f["physical_name"], f["display_name"])
                if token
            )
        ]
        lines = []
        for f in matches[:5]:
            desc = f["business_description"] if f["status"] == "ACTIVE" else ""
            hint = "尚无已确认的业务定义。"
            lines.append(
                f"{f['display_name']}（{f['physical_name']}，{f['data_type']}）{desc or hint}"
            )
        for metric in ctx.metrics_by_id.values():
            if metric["name"].lower() in question.lower():
                lines.append(
                    metric["name"] + "：" + (metric.get("description") or metric["aggregation"])
                )
        return answer(ds, kind, "\n".join(lines) or "请指定要解释的字段或已确认指标。")
    if kind == "explore":
        profile = _quality(db, ctx, fields)
        return answer(
            ds,
            kind,
            profile or "当前没有导入样本画像。请先按关注的指标分组统计，再问“上轮结果有哪些异常？”",
        )
    return answer(ds, kind, f"数据集「{ds.name}」可查看的字段包括{'、'.join(names[:12])}。")


def result_answer(
    dataset,
    outcome,
    processed,
    limit,
    deterministic,
    *,
    insight=False,
    exploration=None,
    question="",
    client=None,
    harness=None,
):
    rows = processed["preview_rows"]
    plan = outcome.plan
    limited = processed["row_count"] >= limit or processed["row_count"] > len(rows)
    if deterministic and plan.query_type == "detail" and not insight:
        text = (
            "当前条件下没有匹配记录。"
            if not rows
            else f"本次返回 {processed['row_count']} 条明细。"
        )
        if limited:
            text += "已达到展示或查询上限，不能据此推断总量。"
        return answer(dataset, "detail", text, limited=limited)
    dimensions = [
        d.alias or outcome.context.allowed_fields_by_id[d.field_id]["display_name"]
        for d in plan.dimensions
    ]
    additive = []
    if deterministic and dimensions:
        if not plan.metric_refs:
            additive.append("record_count")
        for ref in plan.metric_refs:
            metric = outcome.context.metrics_by_id.get(ref.metric_id)
            if metric and metric["aggregation"] in {"SUM", "COUNT"}:
                additive.append(ref.alias or metric["name"])
    if insight:
        suggestions = []
        text = _interpret(
            outcome.context,
            question,
            rows,
            processed["schema"],
            limited,
            dimensions,
            additive,
            client,
            harness,
            exploration,
            suggestions,
        )
        return answer(
            dataset,
            "insight",
            text,
            limited=limited,
            dimensions=dimensions,
            additive=additive,
            suggestions=suggestions,
        )
    focus = []
    if deterministic and not plan.calculation and len(dimensions) == 1 and plan.metric_refs:
        focus = mentioned_groups(processed["all_rows"], dimensions[0], question)
    elif not deterministic and not limited and len(rows) > 1 and len(processed["schema"]) == 2:
        # Free-form SQL can rename the grouping column. Only focus complete,
        # unambiguous label/value pairs, never infer a total from detail rows.
        labels = [c["name"] for c in processed["schema"] if c["type"] == "text"]
        if (len(labels) == 1 and any(c["type"] == "number" for c in processed["schema"])
                and not re.search("id$|phone|mobile|property|email|电话|手机|邮箱", labels[0], re.IGNORECASE)
                and len({str(r.get(labels[0])).casefold() for r in rows}) == len(rows)):
            focus = mentioned_groups(rows, labels[0], question)
            if len(focus) == 1:
                dimensions = labels
    if len(focus) == 1:
        text = summarize(focus, processed["schema"], False, dimensions=dimensions, additive=additive)
    else:
        text = summarize(rows, processed["schema"], limited, dimensions=dimensions, additive=additive)
    return answer(
        dataset,
        "query",
        text,
        limited=limited,
        dimensions=dimensions,
        additive=additive,
        suggestions=["解读刚才的结果"] if len(rows) > 1 else [],
    )


def summarize(rows, schema, limited, *, detailed=False, dimensions=(), additive=()):
    if not rows:
        return "当前条件下没有匹配记录。可以放宽筛选范围再试。"
    scope = (
        f"在返回的 {len(rows)} 行中"
        if not limited
        else f"仅分析当前 {len(rows)} 行，结果可能不完整"
    )
    labels = [c["name"] for c in schema if c["name"] in dimensions or c["type"] == "date"]
    if not labels:
        labels = [
            c["name"]
            for c in schema
            if c["type"] == "text"
            and not re.search(
                "id$|phone|mobile|property|email|电话|手机|邮箱", c["name"], re.IGNORECASE
            )
        ]
    measures = [
        c["name"]
        for c in schema
        if c["type"] == "number"
        and c["name"] not in dimensions
        and not re.search(
            r"(^id$|_id$|编号|编码|^cat\d*$|手机号|电话|年份)", c["name"], re.IGNORECASE
        )
    ]
    if len(rows) == 1 and not limited and len(measures) == 1 and rows[0].get(measures[0]) is not None:
        title = "记录数" if measures[0] == "record_count" else measures[0]
        prefix = "、".join(str(rows[0][k])[:48] for k in labels[:2] if rows[0].get(k) is not None)
        return (prefix + " 的" if prefix else "") + f"{title}为 {rows[0][measures[0]]}。"
    lines = []
    if len(dimensions) == 1 and "record_count" in additive and "record_count" in measures:
        key = dimensions[0]
        counts = [r.get("record_count") for r in rows]
        if all(type(n) is int and n > 0 for n in counts):
            total = sum(counts)
            top = max(counts)
            leaders = [
                str(r.get(key))[:48] if r.get(key) is not None else "未填写"
                for r in rows
                if r.get("record_count") == top
            ]
            scope = (
                f"仅比较已返回的 {len(rows)} 组，占比不代表全部记录。"
                if limited
                else f"本次统计覆盖 {total} 条记录。"
            )
            if len(leaders) == len(rows) and len(rows) > 1:
                return scope + f"按 {key} 分组后，各组均为 {top} 条。"
            prefix = "、".join(leaders[:3]) + (" 等" if len(leaders) > 3 else "")
            if len(leaders) == 1:
                return (
                    scope
                    + f"按 {key} 分组，{prefix} 的记录数最多，共 {top} 条，占所列记录的 {top / total:.1%}。"
                )
            return (
                scope
                + f"按 {key} 分组，{prefix} 的记录数最多"
                + "（并列）"
                + f"，每组 {top} 条，占所列记录的 {top / total:.1%}。"
            )
    for key in measures[:3]:
        title = "记录数" if key == "record_count" else key
        values = [
            (row[key], row)
            for row in rows
            if type(row.get(key)) in (int, float) and math.isfinite(row[key])
        ]
        if not values:
            continue
        values.sort(key=lambda pair: pair[0])
        low, high = values[0][0], values[-1][0]
        if len(values) == 1 or low == high:
            lines.append(f"{title}的非空值为 {high}。")
            continue

        def label(row):
            return "、".join(str(row[k])[:48] for k in labels[:2] if row.get(k) is not None)

        top = label(values[-1][1])
        bottom = label(values[0][1])
        lines.append(
            f"{title}最高为 {high}"
            + (f"（{top}）" if top else "")
            + f"，最低为 {low}"
            + (f"（{bottom}）" if bottom else "")
            + "。"
        )
        if key in additive and low >= 0 and len(values) == len(rows):
            total = sum(v for v, _ in values)
            if total > 0 and math.isfinite(total):
                share = high / total
                lines.append(f"最高一组占当前各组{title}合计的 {share:.1%}。")
                if share > 0.5:
                    lines.append("该组超过其余各组之和，建议核对分组口径和样本覆盖范围。")
        dates = [c["name"] for c in schema if c["type"] == "date"]
        if len(dates) == 1 and len(labels) == 1:
            points = sorted((str(r[dates[0]]), v) for v, r in values if r.get(dates[0]))
            if len(points) == len(values) == len({p[0] for p in points}):
                start, end = points[0], points[-1]
                direction = "上升" if end[1] > start[1] else "下降" if end[1] < start[1] else "持平"
                lines.append(f"从 {start[0]} 到 {end[0]}，首尾对比{direction}。")
        if detailed:
            lines.append(f"最高与最低相差 {high - low:.6g}。")
        if len(values) >= 5:
            q1, _, q3 = quantiles([v for v, _ in values], method="inclusive")
            if q3 <= q1 or (
                len({v for v, _ in values}) <= 4 and all(float(v).is_integer() for v, _ in values)
            ):
                continue
            margin = 1.5 * (q3 - q1)
            unusual = [(v, r) for v, r in values if v < q1 - margin or v > q3 + margin]
            if unusual:
                v, row = unusual[0]
                lines.append(
                    f"按四分位距规则发现 {len(unusual)} 个潜在离群值，例如 {label(row)} {v}，建议核对口径。"
                )
            elif detailed:
                lines.append("按四分位距规则未发现明显离群值。")
    return scope + "，" + (" ".join(lines) or "可查看下方明细，尚无适合比较的数值指标。")

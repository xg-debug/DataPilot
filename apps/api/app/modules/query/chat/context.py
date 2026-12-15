"""Translate approved semantic IDs into compact, readable SQL context."""

from __future__ import annotations


def build_schema(ctx, scores=None):
    source = ctx.llm_context_payload
    tables = []
    names = {}
    for table in source["tables"]:
        columns = []
        for col in table["columns"]:
            field = ctx.allowed_fields_by_id.get(col["id"])
            if not field or field.get("sensitive_risk_reason"):
                continue
            names[col["id"]] = f"{table['physical_name']}.{col['physical_name']}"
            columns.append(
                {
                    k: v
                    for k, v in col.items()
                    if v
                    and (k != "display_name" or v != col["physical_name"])
                    and (k != "description" or field.get("status") == "ACTIVE")
                }
            )
        if columns:
            tables.append({**table, "columns": columns})
    table_names = {t["id"]: t["physical_name"] for t in tables}
    metrics = []
    for m in source.get("metrics", []):
        if m.get("status") != "ACTIVE" or m["table_id"] not in table_names:
            continue
        if m.get("field_id") and m["field_id"] not in names:
            continue
        metrics.append(
            {
                "name": m["name"],
                "description": m.get("description"),
                "aggregation": m["aggregation"],
                "field": names.get(m.get("field_id"), table_names[m["table_id"]] + ".*"),
                "filters": m.get("filters"),
                "time": names.get(m.get("default_time_field_id")),
                "formula_type": m.get("formula_type"),
            }
        )
    joins = []
    for rel in source.get("relations", []):
        keys = rel.get("join_keys") or []
        if keys and all(k["left_field_id"] in names and k["right_field_id"] in names for k in keys):
            joins.append(
                {
                    "cardinality": rel["cardinality"],
                    "keys": [[names[k["left_field_id"]], names[k["right_field_id"]]] for k in keys],
                }
            )
    rules = [
        {
            "table": table_names[r["table_id"]],
            "name": r["name"],
            "filters": [{**f, "field": names.get(f["field_id"])} for f in r["filter_spec"]],
        }
        for r in source.get("table_rules", [])
        if r["table_id"] in table_names
    ]
    examples = [
        ex
        for ex in source.get("sql_examples", [])
        if ex.get("human_confirmed")
        and ex.get("status") == "ACTIVE"
        and set(map(str, ex.get("dependency_field_ids") or [])) <= names.keys()
        and ex.get("dialect") == ("mysql" if ctx.dialect == "mysql" else "postgresql")
    ]
    examples.sort(key=lambda ex: (scores or {}).get(str(ex["id"]), 0), reverse=True)
    schema = {
        **source,
        "tables": tables,
        "metrics": metrics,
        "relations": joins,
        "table_rules": rules,
        "sql_examples": [
            {k: ex[k] for k in ("question", "sql_text", "business_note")} for ex in examples[:3]
        ],
    }
    return schema, names, [str(ex["id"]) for ex in examples[:3]]

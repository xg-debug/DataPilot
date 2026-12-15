from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

_LITERAL_QUOTED_RE = re.compile(r"'(?:''|[^'])*'")


def _normalize_cell(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _compact_date(value: Any) -> bool:
    if not re.fullmatch(r"[0-9]{8}", str(value)):
        return False
    try:
        datetime.strptime(str(value), "%Y%m%d")
        return True
    except ValueError:
        return False


def infer_column_schema(
    columns: List[str],
    rows: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """Infer display column metadata from result rows."""
    schema: List[Dict[str, str]] = []
    for col in columns:
        col_type = "text"
        if re.search(r"(?:^|_)(?:day|date|dt)$|日期$", col, re.IGNORECASE):
            sample = [r[col] for r in rows if r.get(col) is not None]
            if sample and all(_compact_date(v) for v in sample):
                schema.append({"name": col, "label": col, "type": "date"})
                continue
        for row in rows[:50]:
            val = row.get(col)
            if val is None:
                continue
            if isinstance(val, bool):
                col_type = "boolean"
                break
            if isinstance(val, (int, float, Decimal)):
                col_type = "number"
                break
            if isinstance(val, (datetime, date)):
                col_type = "date"
                break
            if isinstance(val, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T\s].*)?", val):
                col_type = "date"
                break
            col_type = "text"
            break
        schema.append({"name": col, "label": col, "type": col_type})
    return schema


def recommend_chart(
    schema: List[Dict[str, str]],
    rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Recommend KPI card, line chart, bar chart, or table based on column shape and row count."""
    if not rows:
        return {"chart_type": "table", "x_field": None, "y_fields": [], "empty": True}

    numeric_cols = [c["name"] for c in schema if c["type"] == "number"]
    date_cols = [c["name"] for c in schema if c["type"] == "date"]
    text_cols = [c["name"] for c in schema if c["type"] == "text"]

    if len(schema) == 2 and schema[1]["name"] == "record_count" and 1 < len(rows) <= 30:
        return {"chart_type": "bar", "x_field": schema[0]["name"],
                "y_fields": ["record_count"], "empty": False}
    if len(rows) == 1 and len(numeric_cols) >= 1 and not date_cols and not text_cols:
        return {
            "chart_type": "kpi",
            "x_field": None,
            "y_fields": numeric_cols[:3],
            "empty": False,
        }
    if date_cols and numeric_cols and len(rows) >= 2:
        return {
            "chart_type": "line",
            "x_field": date_cols[0],
            "y_fields": numeric_cols[:2],
            "empty": False,
        }
    if text_cols and numeric_cols and 1 < len(rows) <= 30:
        return {
            "chart_type": "bar",
            "x_field": text_cols[0],
            "y_fields": numeric_cols[:2],
            "empty": False,
        }
    return {
        "chart_type": "table",
        "x_field": None,
        "y_fields": numeric_cols[:2],
        "empty": False,
    }


def redact_sql_for_display(sql_text: str) -> str:
    """Mask inline string literals and keep parameterized placeholders safe for read-only display."""
    return _LITERAL_QUOTED_RE.sub("'***'", sql_text.strip())


def serialize_rows_payload(
    columns: List[str],
    rows: List[Dict[str, Any]],
) -> tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    schema = infer_column_schema(columns, rows)
    normalized_rows = [{k: _normalize_cell(v) for k, v in row.items()} for row in rows]
    return schema, normalized_rows


def process_execution_result(
    columns: List[str],
    rows: List[Dict[str, Any]],
    *,
    preview_limit: int,
) -> Dict[str, Any]:
    """Compute result schema, chart suggestion, bounded preview rows, and optional JSON payload."""
    schema, normalized_rows = serialize_rows_payload(columns, rows)
    chart = recommend_chart(schema, normalized_rows)
    preview_rows = normalized_rows[:preview_limit]
    full_payload_bytes: Optional[bytes] = None
    if len(normalized_rows) > preview_limit:
        full_payload_bytes = json.dumps(
            {"columns": schema, "rows": normalized_rows},
            ensure_ascii=False,
        ).encode("utf-8")

    return {
        "schema": schema,
        "chart_recommendation": chart,
        "preview_rows": preview_rows,
        "all_rows": normalized_rows,
        "row_count": len(normalized_rows),
        "full_payload_bytes": full_payload_bytes,
    }

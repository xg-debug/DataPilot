from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import DatasetTable
from app.modules.query.execution.executor import MySQLQueryRunner, execute_readonly_sql
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.planner.service import PlannerContext

_ALLOWED_REACT_TOOLS = frozenset(
    {
        "get_table_schema",
        "get_column_profile",
        "get_relation_info",
        "get_metric_definition",
        "validate_sql",
    }
)


def _quote_ident(name: str, dialect: str) -> str:
    if dialect == "mysql":
        safe = name.replace("`", "``")
        return f"`{safe}`"
    safe = name.replace('"', '""')
    return f'"{safe}"'


def _qualified_table_sql(tbl: DatasetTable, dialect: str) -> str:
    if dialect == "sqlite":
        return _quote_ident(tbl.physical_name, dialect)
    if tbl.physical_schema and tbl.physical_schema not in ("", "main", "public"):
        return f"{_quote_ident(tbl.physical_schema, dialect)}.{_quote_ident(tbl.physical_name, dialect)}"
    return _quote_ident(tbl.physical_name, dialect)


@dataclass
class ReActToolTrace:
    """Internal audit record of bounded ReAct batches and server-authorized tool calls."""

    batches_used: int = 0
    calls: List[Dict[str, Any]] = field(default_factory=list)
    evidence_notes: List[Dict[str, Any]] = field(default_factory=list)


class BoundedReActAgent:
    """Server-side Bounded ReAct evidence collector (SDD §6.7: max 2 batches, strict governance)."""

    def __init__(
        self,
        context: PlannerContext,
        *,
        max_batches: Optional[int] = None,
        max_calls_per_batch: int = 4,
    ) -> None:
        settings = get_settings()
        self.context = context
        self.max_batches = max_batches if max_batches is not None else settings.max_react_tool_batches
        self.max_calls_per_batch = max(1, max_calls_per_batch)
        self.trace = ReActToolTrace()

    def model_evidence(self):
        # Raw example values used for local follow-up matching never enter model prompts.
        return [item for item in self.trace.evidence_notes if item["tool"] != "get_column_profile"]

    def _resolve_authorized_table(self, table_ref: str) -> DatasetTable:
        ref = (table_ref or "").strip()
        ref_low = ref.lower()
        for tbl in self.context.tables_by_id.values():
            if ref in (str(tbl.id), tbl.physical_name, tbl.logical_name, tbl.display_name):
                return tbl
            if ref_low in {
                tbl.physical_name.lower(),
                tbl.logical_name.lower(),
                tbl.display_name.lower(),
                f"{tbl.physical_schema}.{tbl.physical_name}".lower(),
            }:
                return tbl
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message=f"ReAct 工具越权拦截：数据表「{table_ref}」不在当前数据集授权范围内。",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    def get_table_schema(self, table_ref: str) -> Dict[str, Any]:
        tbl = self._resolve_authorized_table(table_ref)
        allowed_cols = self.context.allowed_fields_by_table.get(str(tbl.id), [])
        return {
            "table_id": str(tbl.id),
            "physical_name": tbl.physical_name,
            "display_name": tbl.display_name,
            "columns": [
                {
                    "id": str(c["id"]),
                    "physical_name": c["physical_name"],
                    "display_name": c["display_name"],
                    "data_type": c["data_type"],
                    "description": c.get("business_description") or "",
                }
                for c in allowed_cols
            ],
        }

    def get_relation_info(self, table_ref: str) -> List[Dict[str, Any]]:
        tbl = self._resolve_authorized_table(table_ref)
        tid = str(tbl.id)
        out: List[Dict[str, Any]] = []
        for rel in self.context.relations_by_id.values():
            if str(rel.get("left_table_id")) == tid or str(rel.get("right_table_id")) == tid:
                left_tbl = self.context.tables_by_id.get(str(rel["left_table_id"]))
                right_tbl = self.context.tables_by_id.get(str(rel["right_table_id"]))
                out.append(
                    {
                        "relation_id": str(rel["id"]),
                        "left_table": left_tbl.physical_name if left_tbl else str(rel["left_table_id"]),
                        "right_table": right_tbl.physical_name if right_tbl else str(rel["right_table_id"]),
                        "join_type": rel.get("join_type", "LEFT"),
                        "cardinality": rel.get("cardinality", "N:1"),
                        "join_keys": rel.get("join_keys", []),
                    }
                )
        return out

    def get_metric_definition(self, metric_ref: str = "") -> List[Dict[str, Any]]:
        ref_low = (metric_ref or "").strip().lower()
        items = list(self.context.metrics_by_id.values())
        if ref_low and ref_low != "*":
            items = [
                m
                for m in items
                if str(m["id"]).lower() == ref_low or str(m["name"]).lower() == ref_low
            ]
        return [
            {
                "id": str(m["id"]),
                "name": m["name"],
                "aggregation": m["aggregation"],
                "table_id": str(m["table_id"]),
                "field_id": str(m["field_id"]) if m.get("field_id") else None,
                "filters": m.get("filters", []),
                "description": m.get("description", ""),
            }
            for m in items
        ]

    def validate_sql(
        self,
        sql_text: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        try:
            guarded = validate_sql_candidate(sql_text, params or {}, self.context)
            return {
                "allowed": True,
                "safe_sql": guarded.safe_sql,
                "applied_limit": guarded.applied_limit,
            }
        except AppError as exc:
            return {
                "allowed": False,
                "error_code": exc.code,
                "message": exc.message,
            }

    def profile_counts(self, fid, *, db, attempt_id, mysql_runner):
        """Inspect cardinality only. Never expose example values to the decision model."""
        f = self.context.allowed_fields_by_id.get(fid)
        if not f or f.get("sensitive_risk_reason") or self.context.rules:
            raise AppError(code=ErrorCode.SQL_NOT_ALLOWED, message="该字段不可探查。", status_code=403)
        if self.trace.batches_used >= self.max_batches:
            raise AppError(code=ErrorCode.RESOURCE_LIMIT_EXCEEDED, message="探查次数已达上限。", status_code=429)
        table = self._resolve_authorized_table(str(f["table_id"]))
        col = _quote_ident(f["physical_name"], self.context.dialect)
        source = _qualified_table_sql(table, self.context.dialect)
        sql = f"SELECT COUNT({col}) AS present_n, COUNT(DISTINCT {col}) AS distinct_n FROM {source}"
        guard = validate_sql_candidate(sql, {}, self.context, max_rows_limit=1)
        self.trace.batches_used += 1
        self.trace.calls.append({"batch": self.trace.batches_used, "tool": "profile_counts", "field_id": fid})
        out = execute_readonly_sql(db, context=self.context, attempt_id=attempt_id,
                                   safe_sql=guard.safe_sql, params=guard.params, mysql_runner=mysql_runner)
        row = out.rows[0] if out.rows else {}
        return {"field_id": fid, "non_null": row.get("present_n"), "distinct": row.get("distinct_n")}

    def get_column_profile(
        self,
        table_ref: str,
        column_name: str,
        *,
        db: Session,
        attempt_id: uuid.UUID,
        mysql_runner: MySQLQueryRunner,
    ) -> Dict[str, Any]:
        tbl = self._resolve_authorized_table(table_ref)
        col_low = (column_name or "").strip().lower()

        for ff in self.context.forbidden_fields:
            if str(ff["table_id"]) == str(tbl.id) and col_low in {
                str(ff["physical_name"]).lower(),
                str(ff["display_name"]).lower(),
                str(ff["id"]).lower(),
            }:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"ReAct 工具越权拦截：字段「{ff['display_name']}」已被数据治理策略禁止查询。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )

        allowed_cols = self.context.allowed_fields_by_table.get(str(tbl.id), [])
        target_fld = next(
            (
                c
                for c in allowed_cols
                if col_low
                in {
                    str(c["physical_name"]).lower(),
                    str(c["display_name"]).lower(),
                    str(c["id"]).lower(),
                }
            ),
            None,
        )
        if target_fld is None:
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message=f"ReAct 工具越权拦截：字段「{column_name}」不存在或未获查询授权。",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        dialect = self.context.dialect
        q_col = _quote_ident(str(target_fld["physical_name"]), dialect)
        q_tbl = _qualified_table_sql(tbl, dialect)
        profile_sql = (
            f"SELECT DISTINCT {q_col} AS sample_val FROM {q_tbl} "
            f"WHERE {q_col} IS NOT NULL LIMIT 20"
        )
        guarded = validate_sql_candidate(profile_sql, {}, self.context, max_rows_limit=20)
        out = execute_readonly_sql(
            db,
            context=self.context,
            attempt_id=attempt_id,
            safe_sql=guarded.safe_sql,
            params=guarded.params,
            mysql_runner=mysql_runner,
        )
        samples = [
            row["sample_val"]
            for row in out.rows
            if row.get("sample_val") is not None
        ][:20]
        return {
            "table": tbl.physical_name,
            "field_id": str(target_fld["id"]),
            "column": target_fld["physical_name"],
            "display_name": target_fld["display_name"],
            "sample_values": samples,
        }

    def collect_evidence_batch(
        self,
        requests: Sequence[Dict[str, Any]],
        *,
        db: Session,
        attempt_id: uuid.UUID,
        mysql_runner: MySQLQueryRunner,
    ) -> List[Dict[str, Any]]:
        """Execute up to max_calls_per_batch authorized ReAct tools within max_react_tool_batches."""
        if self.trace.batches_used >= self.max_batches:
            raise AppError(
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message=f"工具探索已达到最大批次数上限（{self.max_batches} 批），请直接确认或澄清口径。",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        batch_no = self.trace.batches_used + 1
        self.trace.batches_used = batch_no
        results: List[Dict[str, Any]] = []

        for req in list(requests)[: self.max_calls_per_batch]:
            tool = str(req.get("tool") or "").strip()
            if tool not in _ALLOWED_REACT_TOOLS:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"不允许调用未在白名单中的 ReAct 工具: {tool}",
                    status_code=status.HTTP_403_FORBIDDEN,
                )

            if tool == "get_table_schema":
                payload = self.get_table_schema(str(req.get("table") or ""))
            elif tool == "get_column_profile":
                payload = self.get_column_profile(
                    str(req.get("table") or ""),
                    str(req.get("column") or ""),
                    db=db,
                    attempt_id=attempt_id,
                    mysql_runner=mysql_runner,
                )
            elif tool == "get_relation_info":
                payload = self.get_relation_info(str(req.get("table") or ""))
            elif tool == "get_metric_definition":
                payload = self.get_metric_definition(str(req.get("metric") or ""))
            else:
                payload = self.validate_sql(
                    str(req.get("sql") or ""),
                    req.get("params") if isinstance(req.get("params"), dict) else None,
                )

            item = {"batch": batch_no, "tool": tool, "result": payload}
            results.append(item)
            self.trace.calls.append(
                {
                    "batch": batch_no,
                    "tool": tool,
                    "args": {k: v for k, v in req.items() if k != "tool"},
                }
            )
            self.trace.evidence_notes.append(item)

        return results

    def find_column_matching_value(
        self,
        value: str,
        *,
        base_table_id: str,
        db: Session,
        attempt_id: uuid.UUID,
        mysql_runner: MySQLQueryRunner,
    ) -> Optional[Dict[str, Any]]:
        """Safely probe allowed categorical text columns on base_table via 1 bounded ReAct batch."""
        clean_val = (value or "").strip()
        if not clean_val or self.trace.batches_used >= self.max_batches:
            return None

        allowed_cols = self.context.allowed_fields_by_table.get(base_table_id, [])
        text_cols = [
            c
            for c in allowed_cols
            if any(tok in str(c.get("data_type") or "").upper() for tok in ("TEXT", "CHAR", "STRING"))
        ][: self.max_calls_per_batch]
        if not text_cols:
            return None

        tbl = self.context.tables_by_id.get(base_table_id)
        if tbl is None:
            return None

        batch_reqs = [
            {"tool": "get_column_profile", "table": str(tbl.id), "column": str(c["id"])}
            for c in text_cols
        ]
        batch_res = self.collect_evidence_batch(
            batch_reqs, db=db, attempt_id=attempt_id, mysql_runner=mysql_runner
        )
        for item in batch_res:
            prof = item["result"]
            samples = [str(s) for s in prof.get("sample_values", [])]
            if clean_val in samples or any(s.lower() == clean_val.lower() for s in samples):
                return prof
        return None

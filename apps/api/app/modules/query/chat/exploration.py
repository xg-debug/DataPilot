"""Additional evidence is a projection of the same authorized plan, never free-form SQL."""

from __future__ import annotations

from app.core.errors import AppError
from app.modules.query.execution.executor import execute_readonly_sql
from app.modules.query.execution.result_processor import process_execution_result
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s0_compiler import S0Compiler
from app.modules.query.schemas import DimensionRef


class Exploration:
    def __init__(self, outcome, *, db, attempt_id, mysql_runner, version_id, harness, cancelled):
        self.ctx, self.plan = outcome.context, outcome.plan
        self.db, self.attempt_id, self.mysql_runner = db, attempt_id, mysql_runner
        self.version_id, self.harness, self.cancelled = version_id, harness, cancelled
        self.remaining = 2
        self.options = {}
        if self.plan.join_relation_ids or self.plan.metric_refs:
            return
        fields = self.ctx.allowed_fields_by_table.get(self.plan.base_table_id, [])
        used = {d.field_id for d in self.plan.dimensions}
        for field in fields:
            name = field["display_name"]
            if (
                name
                and name != "record_count"
                and not field.get("sensitive_risk_reason")
                and str(field["id"]) not in used
                and sum(f["display_name"] == name for f in fields) == 1
            ):
                self.options[name] = str(field["id"])
            if len(self.options) == 30:
                break

    def fetch(self, name):
        if not self.remaining or name not in self.options or self.cancelled():
            return None
        self.remaining -= 1
        fid = self.options.pop(name)
        plan = self.plan.model_copy(update={"dimensions": [DimensionRef(field_id=fid)]})
        if not S0Compiler.supports(plan, self.ctx):
            return None
        event = {"field_id": fid, "status": "unavailable"}
        self.harness.retrieved_evidence.setdefault("additional_queries", []).append(event)
        try:
            candidate = S0Compiler.compile_sql(plan, self.ctx)
            guard = validate_sql_candidate(candidate.sql, candidate.params, self.ctx)
            out = execute_readonly_sql(
                self.db,
                context=self.ctx,
                attempt_id=self.attempt_id,
                safe_sql=guard.safe_sql,
                params=guard.params,
                mysql_runner=self.mysql_runner,
            )
        except AppError as exc:
            event["status"] = exc.code
            return None
        if self.version_id != out.version_id or self.cancelled():
            return None
        event.update(status="ok", rows=len(out.rows), duration_ms=out.duration_ms)
        processed = process_execution_result(
            out.columns, out.rows, preview_limit=guard.applied_limit
        )
        return processed["preview_rows"], processed["schema"], len(out.rows) >= guard.applied_limit

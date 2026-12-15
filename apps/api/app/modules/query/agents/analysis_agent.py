from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.modules.query.agents.harness import ExecutionHarness
from app.modules.query.agents.intent_agent import IntentPacket
from app.modules.query.attribution.engine import run_attribution_diagnosis
from app.modules.query.execution.executor import MySQLQueryRunner
from app.modules.query.planner.service import PlannerContext
from app.modules.query.sandbox.runner import build_builtin_analysis_script, run_sandbox_analysis


class AnalysisAgent:
    """Specialist agent for fluctuation attribution diagnosis and sandbox secondary analytics."""

    @staticmethod
    def find_attribution_metric(
        question: str,
        intent: IntentPacket,
        context: PlannerContext,
    ) -> Optional[Dict[str, Any]]:
        metrics = list(context.metrics_by_id.values())
        if not metrics:
            return None

        hints = {h.casefold() for h in intent.metric_hints if h}
        named = [m for m in metrics if m["name"].casefold() in question.casefold()]
        # A longer name may contain the entire name of another metric.
        matches = [
            m
            for m in named
            if not any(
                m["name"].casefold() in other["name"].casefold()
                and len(other["name"]) > len(m["name"])
                for other in named
            )
        ]
        if not matches:
            matches = [m for m in metrics if m["name"].casefold() in hints]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def run_attribution(
        db: Session,
        *,
        context: PlannerContext,
        metric: Dict[str, Any],
        filters,
        attempt_id: uuid.UUID,
        plan_version_id: Optional[uuid.UUID],
        question: str,
        intent: IntentPacket,
        mysql_runner: MySQLQueryRunner,
        harness: ExecutionHarness,
    ) -> Dict[str, Any]:
        return run_attribution_diagnosis(
            db,
            context=context,
            metric=metric,
            scope_filters=filters,
            attempt_id=attempt_id,
            plan_version_id=plan_version_id,
            question=question,
            intent=intent,
            mysql_runner=mysql_runner,
            harness=harness,
        )

    @staticmethod
    def run_deep_analysis(
        *,
        question: str,
        columns: List[str],
        rows: List[Dict[str, Any]],
        statistic: str | None = None,
        harness: ExecutionHarness,
    ) -> Dict[str, Any]:
        kind, script = build_builtin_analysis_script(question, columns, rows, statistic=statistic)
        out = run_sandbox_analysis(code=script, rows=rows)
        summary_payload = {
            "analysis_kind": out.get("analysis_kind") or kind,
            "summary": out.get("summary") or "",
            "input_rows": out.get("input_rows", len(rows)),
            "output_rows": len(out.get("rows") or []),
            "duration_ms": out.get("duration_ms", 0),
        }
        harness.sandbox_summary = summary_payload
        harness.set_node("synthesis", "SUCCEEDED", f"sandbox:{summary_payload['analysis_kind']}")
        return out

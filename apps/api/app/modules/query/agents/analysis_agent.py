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

        q_low = (question or "").lower()
        hints_low = [h.lower() for h in intent.metric_hints if h]

        scored: List[tuple[int, Dict[str, Any]]] = []
        for m in metrics:
            name_low = str(m.get("name") or "").lower()
            desc_low = str(m.get("description") or "").lower()
            ftype = str(m.get("formula_type") or "SIMPLE").upper()
            score = 0
            if name_low and name_low in q_low:
                score += 100
            for hint in hints_low:
                if hint == name_low:
                    score += 90
                elif hint in name_low or hint in desc_low:
                    score += 50
            if ftype == "MULTIPLICATIVE":
                score += 20
            elif ftype in {"RATIO", "ADDITIVE"}:
                score += 10
            if score > 0:
                scored.append((score, m))

        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return scored[0][1]

        # If only one declarative metric exists, allow attribution on it directly
        declarative = [
            m for m in metrics if str(m.get("formula_type") or "SIMPLE").upper() != "SIMPLE"
        ]
        if len(declarative) == 1:
            return declarative[0]
        if len(metrics) == 1:
            return metrics[0]
        return None

    @staticmethod
    def run_attribution(
        db: Session,
        *,
        context: PlannerContext,
        metric: Dict[str, Any],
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
        harness: ExecutionHarness,
    ) -> Dict[str, Any]:
        kind, script = build_builtin_analysis_script(question, columns, rows)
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

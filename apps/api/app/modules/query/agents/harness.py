from __future__ import annotations

import time
from typing import Any, Dict, Optional

from app.core.config import Settings, get_settings

NODE_NAMES = (
    "intent",
    "retrieval",
    "plan",
    "sql_guard",
    "execution",
    "attribution",
    "synthesis",
)


class ExecutionHarness:
    """Runtime budget guard and 7-node observability recorder for QueryTrace (D-14 / D-16 / AC-60)."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self.started_at = time.perf_counter()
        self.budgets: Dict[str, int] = {
            "max_sql_repairs": self._settings.max_sql_repairs,
            "max_react_batches": self._settings.max_react_tool_batches,
            "max_attribution_depth": self._settings.attribution_max_depth,
            "max_attribution_sqls": self._settings.attribution_max_sqls,
            "sandbox_max_rows": self._settings.sandbox_max_rows,
            "sandbox_timeout_seconds": self._settings.sandbox_timeout_seconds,
        }
        self.model_tier_usage: Dict[str, Dict[str, Any]] = {
            "fast": {
                "model": self._settings.resolved_fast_model or "rule-fallback",
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "duration_ms": 0,
            },
            "strong": {
                "model": self._settings.resolved_strong_model or "s0-deterministic",
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "duration_ms": 0,
            },
        }
        self.retrieved_evidence: Dict[str, Any] = {}
        self.example_scores: Optional[Dict[str, float]] = None
        self.node_statuses: Dict[str, Dict[str, Any]] = {
            name: {"status": "SKIPPED", "detail": None} for name in NODE_NAMES
        }
        self.diagnosis_tree: Optional[Dict[str, Any]] = None
        self.sandbox_summary: Optional[Dict[str, Any]] = None

    def record_model_usage(self, usage: Optional[Dict[str, Any]]) -> None:
        if not usage:
            return
        tier = str(usage.get("tier") or "strong")
        if tier not in self.model_tier_usage:
            tier = "strong"
        bucket = self.model_tier_usage[tier]
        if usage.get("model"):
            bucket["model"] = str(usage["model"])
        bucket["calls"] += 1
        bucket["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        bucket["completion_tokens"] += int(usage.get("completion_tokens") or 0)
        bucket["duration_ms"] += int(usage.get("duration_ms") or 0)

    def set_node(self, node: str, status: str, detail: Optional[str] = None) -> None:
        if node in self.node_statuses:
            self.node_statuses[node] = {"status": status, "detail": detail}

    def total_duration_ms(self) -> int:
        return max(0, int((time.perf_counter() - self.started_at) * 1000))

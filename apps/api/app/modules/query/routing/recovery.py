from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from app.core.errors import AppError, ErrorCode

StrategyName = Literal["S0", "S1", "S2", "S3"]

_EVIDENCE_ERROR_HINTS = (
    "no such column",
    "column",
    "does not exist",
    "unknown column",
    "no such table",
    "undefinedcolumn",
    "syntax",
    "ambiguous",
    "无法识别",
)

_S2_ESCALATION_HINTS = ("join", "window", "over", "cte", "group by", "aggregate")
_S3_ESCALATION_HINTS = ("subquery", "nested", "cohort", "lag", "lead")


@dataclass(frozen=True)
class RecoveryDecision:
    """Bounded recovery and strategy-escalation policy result (SDD §6.8)."""

    should_retry: bool
    next_strategy: StrategyName
    trigger_react: bool
    react_reason: Optional[str] = None
    stop_reason: Optional[str] = None


def decide_recovery(
    exc: AppError,
    *,
    current_strategy: StrategyName,
    repair_round: int,
    max_repairs: int,
    react_batches_used: int,
    max_react_batches: int,
) -> RecoveryDecision:
    """Determine whether to retry, escalate strategy, trigger Bounded ReAct, or hard-stop."""
    # Never mask S0 deterministic compiler errors or bypass 403/timeout/model-unavailable governance
    if exc.code == ErrorCode.QUERY_TIMEOUT:
        return RecoveryDecision(False, current_strategy, False, stop_reason="QUERY_TIMEOUT")
    if exc.code == ErrorCode.MODEL_UNAVAILABLE:
        return RecoveryDecision(False, current_strategy, False, stop_reason="MODEL_UNAVAILABLE")
    if exc.status_code == 403:
        return RecoveryDecision(False, current_strategy, False, stop_reason="GOVERNANCE_FORBIDDEN")
    if current_strategy == "S0":
        return RecoveryDecision(False, current_strategy, False, stop_reason="S0_NO_SILENT_FALLBACK")
    if repair_round >= max_repairs:
        return RecoveryDecision(False, current_strategy, False, stop_reason="REPAIR_BUDGET_EXHAUSTED")

    msg_low = (exc.message or "").lower()
    trigger_react = react_batches_used < max_react_batches and any(
        tok in msg_low for tok in _EVIDENCE_ERROR_HINTS
    )

    next_strategy: StrategyName = current_strategy
    if current_strategy == "S1" and any(tok in msg_low for tok in _S2_ESCALATION_HINTS):
        next_strategy = "S2"
    elif current_strategy == "S2" and any(tok in msg_low for tok in _S3_ESCALATION_HINTS):
        next_strategy = "S3"

    return RecoveryDecision(
        should_retry=True,
        next_strategy=next_strategy,
        trigger_react=trigger_react,
        react_reason=exc.message if trigger_react else None,
    )

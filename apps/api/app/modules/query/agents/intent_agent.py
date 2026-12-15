from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class IntentPacket(BaseModel):
    """Internal trace and specialist metadata. Contains no SQL or bound values."""

    model_config = ConfigDict(extra="forbid")

    intent_type: Literal[
        "data_query",
        "attribution",
        "deep_analysis",
        "clarify",
        "unsupported",
        "overview",
        "definition",
        "suggestions",
        "interpret",
        "explore",
        "insight",
    ] = "data_query"
    inherit_previous: bool = False
    group_by: Optional[str] = Field(default=None, max_length=200)
    secondary_intents: List[str] = Field(default_factory=list)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    metric_hints: List[str] = Field(default_factory=list)
    dimension_hints: List[str] = Field(default_factory=list)
    time_window: Optional[str] = None
    compare_window: Optional[str] = None
    inherited_periods: Optional[tuple[str, str]] = Field(default=None, exclude=True)
    used_fallback: bool = False

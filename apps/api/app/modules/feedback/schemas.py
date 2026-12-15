from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class FeedbackStatus(str, Enum):
    PENDING = "PENDING"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class ResolutionType(str, Enum):
    FIXED = "FIXED"
    NO_FIX_NEEDED = "NO_FIX_NEEDED"


class CreateFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_id: Optional[str] = None
    feedback_type: Literal["accurate", "inaccurate"]
    reason_type: Optional[str] = None
    comment: Optional[str] = Field(default=None, max_length=2000)


class PatchFeedbackRequest(BaseModel):
    """Three-state feedback transition with reopen support (P-06)."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["resolve", "close", "reopen"]
    resolution_type: Optional[ResolutionType] = None
    resolution_note: Optional[str] = Field(default=None, max_length=2000)

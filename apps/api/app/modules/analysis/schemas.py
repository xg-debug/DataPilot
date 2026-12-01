from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class SaveAnalysisRequest(BaseModel):
    """Create independent saved analysis UUID; duplicate names allowed (P-07)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    plan_json: Dict[str, Any]
    query_result_id: str


class UpdateAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)


class RerunAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["original", "temporary"] = "original"
    overrides: Optional[Dict[str, Any]] = None

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class SemanticStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    NEEDS_REVALIDATION = "NEEDS_REVALIDATION"
    DISABLED = "DISABLED"


class AggregationType(str, Enum):
    SUM = "SUM"
    COUNT = "COUNT"
    COUNT_DISTINCT = "COUNT_DISTINCT"
    AVG = "AVG"
    MAX = "MAX"
    MIN = "MIN"


class TermUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    aliases: List[str] = Field(default_factory=list)
    description: str
    target_type: Optional[str] = None
    target_id: Optional[str] = None
    status: SemanticStatus = SemanticStatus.DRAFT


class MetricUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str
    table_id: str
    aggregation: AggregationType
    field_id: Optional[str] = None
    filters: List[Dict[str, Any]] = Field(default_factory=list)
    default_time_field_id: Optional[str] = None
    status: SemanticStatus = SemanticStatus.DRAFT

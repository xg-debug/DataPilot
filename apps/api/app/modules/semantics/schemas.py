from __future__ import annotations

from enum import Enum
from typing import Any, List, Literal, Optional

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


class FormulaType(str, Enum):
    SIMPLE = "SIMPLE"
    MULTIPLICATIVE = "MULTIPLICATIVE"
    ADDITIVE = "ADDITIVE"
    RATIO = "RATIO"


class RelationCardinality(str, Enum):
    ONE_TO_ONE = "1:1"
    ONE_TO_MANY = "1:N"
    MANY_TO_ONE = "N:1"
    MANY_TO_MANY = "N:M"


class RelationSource(str, Enum):
    PK_FK = "PK_FK"
    AI_CANDIDATE = "AI_CANDIDATE"
    MANUAL = "MANUAL"


class SqlDialect(str, Enum):
    POSTGRESQL = "postgresql"
    MYSQL = "mysql"


class FieldUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    business_description: Optional[str] = Field(default=None, max_length=1000)
    is_query_allowed: Optional[bool] = None
    status: Optional[SemanticStatus] = None


class FieldBatchConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_ids: List[str] = Field(..., min_length=1)


class TermUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    aliases: List[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=2000)
    target_type: Optional[Literal["METRIC", "FIELD", "TABLE", "NONE"]] = None
    target_id: Optional[str] = Field(default=None, max_length=64)
    status: SemanticStatus = SemanticStatus.DRAFT


class TermPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    aliases: Optional[List[str]] = None
    description: Optional[str] = Field(default=None, max_length=2000)
    target_type: Optional[Literal["METRIC", "FIELD", "TABLE", "NONE"]] = None
    target_id: Optional[str] = Field(default=None, max_length=64)
    status: Optional[SemanticStatus] = None


class MetricFilterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str = Field(..., min_length=1, max_length=64)
    op: Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "is_null", "is_not_null"]
    value: Any = None


class MetricUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    table_id: str = Field(..., min_length=1, max_length=64)
    aggregation: AggregationType
    field_id: Optional[str] = Field(default=None, max_length=64)
    filters: List[MetricFilterSpec] = Field(default_factory=list)
    formula_type: FormulaType = FormulaType.SIMPLE
    decomposition: Optional[dict[str, Any]] = None
    attribution_dimensions: List[dict[str, Any]] = Field(default_factory=list)
    default_time_field_id: Optional[str] = Field(default=None, max_length=64)
    status: SemanticStatus = SemanticStatus.DRAFT


class MetricPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    table_id: Optional[str] = Field(default=None, max_length=64)
    aggregation: Optional[AggregationType] = None
    field_id: Optional[str] = Field(default=None, max_length=64)
    filters: Optional[List[MetricFilterSpec]] = None
    formula_type: Optional[FormulaType] = None
    decomposition: Optional[dict[str, Any]] = None
    attribution_dimensions: Optional[List[dict[str, Any]]] = None
    default_time_field_id: Optional[str] = Field(default=None, max_length=64)
    status: Optional[SemanticStatus] = None


class MetricFormulaDraftRequest(BaseModel):
    """Request AI/heuristic draft of a declarative metric decomposition formula (FR-11)."""

    model_config = ConfigDict(extra="forbid")
    table_id: str = Field(..., min_length=1, max_length=64)
    metric_name: str = Field(default="", max_length=120)
    total_field_id: Optional[str] = Field(default=None, max_length=64)


class JoinKeyPair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left_field_id: str = Field(..., min_length=1, max_length=64)
    right_field_id: str = Field(..., min_length=1, max_length=64)


class RelationUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left_table_id: str = Field(..., min_length=1, max_length=64)
    right_table_id: str = Field(..., min_length=1, max_length=64)
    join_keys: List[JoinKeyPair] = Field(..., min_length=1)
    cardinality: RelationCardinality
    source: RelationSource = RelationSource.MANUAL
    risk_warning: Optional[str] = Field(default=None, max_length=255)
    status: SemanticStatus = SemanticStatus.DRAFT


class RelationPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    join_keys: Optional[List[JoinKeyPair]] = Field(default=None, min_length=1)
    cardinality: Optional[RelationCardinality] = None
    risk_warning: Optional[str] = Field(default=None, max_length=255)
    status: Optional[SemanticStatus] = None


class SqlExampleUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(..., min_length=1, max_length=2000)
    sql_text: str = Field(..., min_length=1, max_length=10000)
    dialect: SqlDialect
    business_note: str = Field(default="", max_length=2000)
    dependency_field_ids: List[str] = Field(default_factory=list)
    human_confirmed: bool = False
    status: SemanticStatus = SemanticStatus.DRAFT


class SqlExamplePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Optional[str] = Field(default=None, min_length=1, max_length=2000)
    sql_text: Optional[str] = Field(default=None, min_length=1, max_length=10000)
    dialect: Optional[SqlDialect] = None
    business_note: Optional[str] = Field(default=None, max_length=2000)
    dependency_field_ids: Optional[List[str]] = None
    human_confirmed: Optional[bool] = None
    status: Optional[SemanticStatus] = None


class StageSqlFromTurnRequest(BaseModel):
    """Submit a succeeded turn's SQL into the DRAFT Staging queue for human confirmation (D-15 / AC-63)."""

    model_config = ConfigDict(extra="forbid")
    turn_id: str = Field(..., min_length=1, max_length=64)
    business_note: str = Field(default="", max_length=2000)


class SqlExampleConfirmRequest(BaseModel):
    """Explicit human confirmation promoting a DRAFT/Staging SQL example into ACTIVE retrieval."""

    model_config = ConfigDict(extra="forbid")
    business_note: Optional[str] = Field(default=None, max_length=2000)
    question: Optional[str] = Field(default=None, min_length=1, max_length=2000)


class RuleUpsertRequest(BaseModel):
    """Create a table-scoped mandatory business filter rule (FR-13 / AC-62)."""

    model_config = ConfigDict(extra="forbid")
    table_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    filter_spec: List[MetricFilterSpec] = Field(..., min_length=1)
    status: SemanticStatus = SemanticStatus.DRAFT


class RulePatchRequest(BaseModel):
    """Update a table-scoped business filter rule."""

    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    filter_spec: Optional[List[MetricFilterSpec]] = Field(default=None, min_length=1)
    status: Optional[SemanticStatus] = None

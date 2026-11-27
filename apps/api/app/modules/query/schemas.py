from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class QueryAttemptStatus(str, Enum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    WAITING_CLARIFICATION = "WAITING_CLARIFICATION"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


class MetricRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric_id: str
    alias: str


class DimensionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str


class FilterCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str
    op: Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "like"]
    value: Any


class TimeRangeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str
    expression: str
    timezone: str = "Asia/Shanghai"


class OrderBySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str
    direction: Literal["asc", "desc"] = "desc"


class ResolvedQueryPlan(BaseModel):
    """Canonical structured QueryPlan aligned with SDD V1.2 §5.2."""

    model_config = ConfigDict(extra="forbid")
    plan_version: int = Field(..., ge=1)
    dataset_id: str
    execution_domain_id: str
    query_type: Literal["aggregation", "detail", "trend", "comparison"]
    base_table_id: str
    metric_refs: List[MetricRef] = Field(default_factory=list)
    dimensions: List[DimensionRef] = Field(default_factory=list)
    filters: List[FilterCondition] = Field(default_factory=list)
    time_range: Optional[TimeRangeSpec] = None
    join_relation_ids: List[str] = Field(default_factory=list)
    order_by: List[OrderBySpec] = Field(default_factory=list)
    limit: Optional[int] = Field(default=200, ge=1, le=10000)
    schema_revision: int = Field(..., ge=1)
    semantic_revision: int = Field(..., ge=0)


class PlanPatchOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal[
        "add_filter",
        "replace_filter",
        "remove_filter",
        "replace_time_range",
        "add_dimension",
        "remove_dimension",
        "replace_metric",
        "replace_sort",
        "replace_limit",
        "reset_plan",
    ]
    target_id: Optional[str] = None
    value: Optional[Any] = None


class PlanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_plan_version: int = Field(..., ge=1)
    operations: List[PlanPatchOp] = Field(default_factory=list)


class SQLCandidate(BaseModel):
    """Generated SQL candidate; never trusted until validated by SqlGuard (SDD §6.3)."""

    model_config = ConfigDict(extra="forbid")
    strategy: str
    sql: str
    dialect: Literal["postgresql", "mysql"]
    params: Dict[str, Any] = Field(default_factory=dict)
    plan_version: int = Field(..., ge=1)
    referenced_metric_ids: List[str] = Field(default_factory=list)


class QueryStreamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    dataset_id: str
    question: str = Field(..., min_length=1, max_length=2000)
    base_plan_version: Optional[int] = None
    client_request_id: str = Field(..., min_length=8, max_length=128)


class ClarifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clarification_id: str
    answer: str = Field(..., min_length=1, max_length=2000)
    base_plan_version: int = Field(..., ge=1)
    idempotency_key: str = Field(..., min_length=8, max_length=128)


class ExportFormat(str, Enum):
    CSV = "CSV"
    XLSX = "XLSX"


class ExportScope(str, Enum):
    FULL_RESULT = "FULL_RESULT"
    CURRENT_VIEW = "CURRENT_VIEW"


class ExportSourceMode(str, Enum):
    EXCEL_VERSION = "EXCEL_VERSION"
    MYSQL_REQUERY = "MYSQL_REQUERY"
    SAVED_SNAPSHOT = "SAVED_SNAPSHOT"


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: ExportFormat = ExportFormat.CSV
    scope: ExportScope = ExportScope.FULL_RESULT
    source_mode: ExportSourceMode
    snapshot_id: Optional[str] = None
    expected_version: Optional[str] = None

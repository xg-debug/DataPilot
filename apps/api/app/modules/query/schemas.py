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
    alias: Optional[str] = None


class FilterCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str
    op: Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "like", "is_null", "is_not_null"]
    value: Any = None


class TimeRangeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str
    expression: str
    timezone: str = "Asia/Shanghai"


class OrderBySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str
    direction: Literal["asc", "desc"] = "desc"


class MetricCalculation(BaseModel):
    """A display target is applied after aggregation, never to the denominator."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    operation: Literal["group", "rank", "cumulative", "share"]
    metric: str = Field(min_length=1, max_length=200)
    dimension: str = Field(min_length=1, max_length=200)
    partition: Optional[str] = None
    focus: str | float | int | None = None
    top_n: Optional[int] = Field(default=None, ge=1, le=10000)
    output: Optional[str] = Field(default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,48}$")


class ResolvedQueryPlan(BaseModel):
    """Canonical structured QueryPlan aligned with SDD V1.2 §5.2."""

    model_config = ConfigDict(extra="forbid")
    plan_version: int = Field(..., ge=1)
    dataset_id: str
    execution_domain_id: str
    query_type: Literal["aggregation", "detail", "trend", "comparison"]
    base_table_id: str
    calculation: Optional[MetricCalculation] = None
    metric_refs: List[MetricRef] = Field(default_factory=list)
    dimensions: List[DimensionRef] = Field(default_factory=list)
    filters: List[FilterCondition] = Field(default_factory=list)
    time_range: Optional[TimeRangeSpec] = None
    join_relation_ids: List[str] = Field(default_factory=list)
    order_by: List[OrderBySpec] = Field(default_factory=list)
    limit: Optional[int] = Field(default=200, ge=1, le=10000)
    schema_revision: int = Field(..., ge=1)
    semantic_revision: int = Field(..., ge=0)
    clarified_fields: Dict[str, Any] = Field(default_factory=dict)
    is_temporary_metric: bool = False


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


class SQLConstructionStep(BaseModel):
    """Structured step inside S2 Plan-First SQLConstructionPlan (SDD §6.1 / §6.5)."""

    model_config = ConfigDict(extra="forbid")
    step_id: str = Field(..., min_length=1, max_length=64)
    kind: Literal["read", "filter", "join", "aggregate", "window", "cte", "sort", "limit"]
    description: str = Field(..., min_length=1, max_length=500)
    target_tables: List[str] = Field(default_factory=list)
    output_grain: str = ""


class SQLConstructionPlan(BaseModel):
    """Inspectable structural SQL execution plan produced by S2."""

    model_config = ConfigDict(extra="forbid")
    summary: str = Field(..., min_length=1, max_length=500)
    join_path: List[str] = Field(default_factory=list)
    uses_cte: bool = False
    uses_window: bool = False
    output_grain: str = ""
    steps: List[SQLConstructionStep] = Field(default_factory=list)


class SubtaskNode(BaseModel):
    """Single subtask node in S3 Divide-and-Conquer DAG (SDD §6.5)."""

    model_config = ConfigDict(extra="forbid")
    subtask_id: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=500)
    depends_on: List[str] = Field(default_factory=list)
    output_grain: str = ""
    cte_name: str = ""


class SubtaskDAG(BaseModel):
    """Directed acyclic decomposition graph synthesized by S3 into single CTE SQL."""

    model_config = ConfigDict(extra="forbid")
    summary: str = Field(..., min_length=1, max_length=500)
    final_grain: str = ""
    combination_strategy: str = "cte_pipeline"
    nodes: List[SubtaskNode] = Field(default_factory=list)


class SQLCandidate(BaseModel):
    """Generated SQL candidate; never trusted until validated by SqlGuard (SDD §6.3)."""

    model_config = ConfigDict(extra="forbid")
    strategy: str
    sql: str
    dialect: Literal["postgresql", "mysql", "sqlite"] = "postgresql"
    params: Dict[str, Any] = Field(default_factory=dict)
    plan_version: int = Field(default=1, ge=1)
    referenced_metric_ids: List[str] = Field(default_factory=list)
    referenced_tables: List[str] = Field(default_factory=list)
    referenced_fields: List[str] = Field(default_factory=list)
    confidence: float = 1.0
    construction_plan: Optional[Dict[str, Any]] = None
    subtask_dag: Optional[Dict[str, Any]] = None


class SessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str
    title: Optional[str] = Field(default=None, max_length=200)


class QueryStreamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    dataset_id: str
    question: str = Field(..., min_length=1, max_length=2000)
    base_plan_version: Optional[int] = None
    client_request_id: str = Field(..., min_length=8, max_length=128)
    plan_patch: Optional[PlanPatch] = None
    live_updates: bool = False
    table_ids: List[str] = Field(default_factory=list, max_length=100)
    analysis_mode: Literal['auto', 'attribution', 'pareto', 'quantile'] = 'auto'


class ClarifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clarification_id: str
    answer: str = Field(..., min_length=1, max_length=2000)
    selection: Optional[Dict[str, Any]] = None
    base_plan_version: int = Field(default=1, ge=1)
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

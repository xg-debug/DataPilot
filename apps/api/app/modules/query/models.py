from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.datasets import models as _dataset_models  # noqa: F401
from app.modules.identity import models as _identity_models  # noqa: F401

_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")


class QuerySession(Base):
    """Conversational analytics session bound to one user and one dataset."""

    __tablename__ = "query_session"
    __table_args__ = (
        Index("ix_query_session_owner_created", "owner_id", "created_at"),
        Index("ix_query_session_dataset_owner", "dataset_id", "owner_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="未命名分析")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class QueryTurn(Base):
    """Single user natural-language question or follow-up within a session."""

    __tablename__ = "query_turn"
    __table_args__ = (
        CheckConstraint(
            "status IN ('CREATED', 'RUNNING', 'WAITING_CLARIFICATION', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'INTERRUPTED')",
            name="ck_query_turn_status",
        ),
        Index("ix_query_turn_session_created", "session_id", "created_at"),
        Index("ix_query_turn_owner_client_req", "owner_id", "client_request_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer_json: Mapped[Optional[dict[str, Any]]] = mapped_column(_JSON_VARIANT, nullable=True)
    parent_turn_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="CREATED", server_default="CREATED"
    )
    client_request_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class QueryAttempt(Base):
    """Individual execution attempt for a turn (initial run or post-clarification resume)."""

    __tablename__ = "query_attempt"
    __table_args__ = (
        CheckConstraint(
            "status IN ('CREATED', 'RUNNING', 'WAITING_CLARIFICATION', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'INTERRUPTED')",
            name="ck_query_attempt_status",
        ),
        UniqueConstraint("turn_id", "attempt_no", name="uq_query_attempt_turn_no"),
        Index("ix_query_attempt_owner_status", "owner_id", "status"),
        Index("ix_query_attempt_session_status", "session_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="CREATED", server_default="CREATED"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class QueryPlanVersion(Base):
    """Immutable ResolvedQueryPlan snapshot for follow-ups, repair, and saved analyses."""

    __tablename__ = "query_plan_version"
    __table_args__ = (
        UniqueConstraint("turn_id", "version_no", name="uq_query_plan_version_turn_no"),
        Index("ix_query_plan_version_turn_created", "turn_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    plan_json: Mapped[dict[str, Any]] = mapped_column(_JSON_VARIANT, nullable=False, default=dict)
    is_temporary_metric: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    schema_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    semantic_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class QueryClarification(Base):
    """Clarification prompt and user selection linked to a waiting query turn."""

    __tablename__ = "query_clarification"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'ANSWERED', 'CANCELLED')",
            name="ck_query_clarification_status",
        ),
        Index("ix_query_clarification_turn", "turn_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_attempt.id", ondelete="CASCADE"),
        nullable=False,
    )
    clarification_type: Mapped[str] = mapped_column(String(48), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    answer_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    selection_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING", server_default="PENDING"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class QueryExecution(Base):
    """Internal SQL generation, guard, repair, and execution audit log."""

    __tablename__ = "query_execution"
    __table_args__ = (
        CheckConstraint(
            "strategy IN ('S0', 'S1', 'S2', 'S3')",
            name="ck_query_execution_strategy",
        ),
        CheckConstraint(
            "status IN ('CREATED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="ck_query_execution_status",
        ),
        Index("ix_query_execution_attempt_created", "attempt_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_attempt.id", ondelete="CASCADE"),
        nullable=False,
    )
    plan_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_plan_version.id", ondelete="SET NULL"),
        nullable=True,
    )
    repair_round: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    strategy: Mapped[str] = mapped_column(String(16), nullable=False)
    sql_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    bind_params_ciphertext: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rows_returned: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="CREATED", server_default="CREATED"
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    strategy_artifact_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class QueryResult(Base):
    """Persisted query result metadata, schema, bounded preview rows, and MinIO cache ref."""

    __tablename__ = "query_result"
    __table_args__ = (
        Index("ix_query_result_owner_created", "owner_id", "created_at"),
        Index("ix_query_result_turn", "turn_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_execution.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    result_location: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    schema_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    preview_rows_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    chart_recommendation_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    source_dataset_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    is_full_snapshot: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ExportJob(Base):
    """Authorized CSV/XLSX export job with provenance, coverage flag, and MinIO key (P-05/AC-50~52)."""

    __tablename__ = "export_job"
    __table_args__ = (
        CheckConstraint("format IN ('CSV', 'XLSX')", name="ck_export_job_format"),
        CheckConstraint(
            "scope IN ('FULL_RESULT', 'CURRENT_VIEW')", name="ck_export_job_scope"
        ),
        CheckConstraint(
            "source_mode IN ('EXCEL_VERSION', 'MYSQL_REQUERY', 'SAVED_SNAPSHOT')",
            name="ck_export_job_source_mode",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'EXPIRED', 'DELETED')",
            name="ck_export_job_status",
        ),
        Index("ix_export_job_owner_created", "owner_id", "created_at"),
        Index("ix_export_job_dataset", "dataset_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="SET NULL"),
        nullable=True,
    )
    result_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_result.id", ondelete="SET NULL"),
        nullable=True,
    )
    execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_execution.id", ondelete="SET NULL"),
        nullable=True,
    )
    background_task_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("background_task.id", ondelete="SET NULL"),
        nullable=True,
    )
    file_object_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    scope: Mapped[str] = mapped_column(String(24), nullable=False)
    source_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    source_dataset_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    export_executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    snapshot_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid(as_uuid=True), nullable=True)
    is_complete_coverage: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SUCCEEDED", server_default="SUCCEEDED"
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class QueryTrace(Base):
    """End-to-end observability trace for intent routing, tiered model usage, RRF pruning, and 7 nodes (D-14 / AC-60)."""

    __tablename__ = "query_trace"
    __table_args__ = (
        Index("ix_query_trace_turn_created", "turn_id", "created_at"),
        Index("ix_query_trace_owner_ds_created", "owner_id", "dataset_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_attempt.id", ondelete="CASCADE"),
        nullable=False,
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    intent_json: Mapped[dict[str, Any]] = mapped_column(_JSON_VARIANT, nullable=False, default=dict)
    routed_agent: Mapped[str] = mapped_column(
        String(32), nullable=False, default="QueryAgent", server_default="QueryAgent"
    )
    model_tier_usage_json: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict
    )
    retrieved_evidence_json: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict
    )
    node_statuses_json: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict
    )
    diagnosis_tree_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    sandbox_summary_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    total_duration_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

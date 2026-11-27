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
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.datasets import models as _dataset_models  # noqa: F401

_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")

_SEMANTIC_STATUS_SQL = "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')"


class TableRelation(Base):
    """Dataset-scoped join relationship with human approval and cardinality risk metadata."""

    __tablename__ = "table_relation"
    __table_args__ = (
        CheckConstraint(
            "cardinality IN ('1:1', '1:N', 'N:1', 'N:M')",
            name="ck_table_relation_cardinality",
        ),
        CheckConstraint(
            "source IN ('PK_FK', 'AI_CANDIDATE', 'MANUAL')",
            name="ck_table_relation_source",
        ),
        CheckConstraint(_SEMANTIC_STATUS_SQL, name="ck_table_relation_status"),
        Index("ix_table_relation_dataset_status", "dataset_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    left_table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_table.id", ondelete="CASCADE"),
        nullable=False,
    )
    right_table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_table.id", ondelete="CASCADE"),
        nullable=False,
    )
    join_keys: Mapped[list[dict[str, str]]] = mapped_column(_JSON_VARIANT, nullable=False)
    cardinality: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="MANUAL", server_default="MANUAL"
    )
    risk_warning: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    affected_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SemanticTerm(Base):
    """Business glossary term and aliases bound to a dataset or semantic target."""

    __tablename__ = "semantic_term"
    __table_args__ = (
        CheckConstraint(_SEMANTIC_STATUS_SQL, name="ck_semantic_term_status"),
        Index("ix_semantic_term_dataset_name", "dataset_id", "name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    aliases: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False, default=list)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    target_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    target_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    affected_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class MetricDefinition(Base):
    """Structured business metric definition requiring review before query use (AC-13)."""

    __tablename__ = "metric_definition"
    __table_args__ = (
        CheckConstraint(
            "aggregation IN ('SUM', 'COUNT', 'COUNT_DISTINCT', 'AVG', 'MAX', 'MIN')",
            name="ck_metric_definition_aggregation",
        ),
        CheckConstraint(_SEMANTIC_STATUS_SQL, name="ck_metric_definition_status"),
        Index("ix_metric_definition_dataset_name", "dataset_id", "name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_table.id", ondelete="CASCADE"),
        nullable=False,
    )
    aggregation: Mapped[str] = mapped_column(String(32), nullable=False)
    field_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_field.id", ondelete="SET NULL"),
        nullable=True,
    )
    filters: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    default_time_field_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_field.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    affected_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SqlExample(Base):
    """Curated SQL few-shot example gated by explicit human confirmation (P-06 / AC-55)."""

    __tablename__ = "sql_example"
    __table_args__ = (
        CheckConstraint("dialect IN ('postgresql', 'mysql')", name="ck_sql_example_dialect"),
        CheckConstraint(_SEMANTIC_STATUS_SQL, name="ck_sql_example_status"),
        Index("ix_sql_example_dataset_status_dialect", "dataset_id", "status", "dialect"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    sql_text: Mapped[str] = mapped_column(Text, nullable=False)
    dialect: Mapped[str] = mapped_column(String(32), nullable=False)
    business_note: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    dependency_field_ids: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    human_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    affected_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    schema_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    semantic_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

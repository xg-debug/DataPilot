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
from app.modules.identity import models as _identity_models  # noqa: F401

_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")


class Datasource(Base):
    """Reusable MySQL read-only datasource connection with encrypted credentials (P-09)."""

    __tablename__ = "datasource"
    __table_args__ = (
        CheckConstraint("kind IN ('MYSQL')", name="ck_datasource_kind"),
        CheckConstraint("status IN ('CONNECTED', 'ERROR')", name="ck_datasource_status"),
        Index("ix_datasource_owner_name", "owner_id", "name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(
        String(32), nullable=False, default="MYSQL", server_default="MYSQL"
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=3306, server_default="3306")
    database_name: Mapped[str] = mapped_column(String(128), nullable=False)
    username: Mapped[str] = mapped_column(String(128), nullable=False)
    config_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="CONNECTED", server_default="CONNECTED"
    )
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Dataset(Base):
    """Personal dataset owned by one user and bound to one execution domain (D-03 / P-08 / P-09)."""

    __tablename__ = "dataset"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('EXCEL', 'CSV', 'MYSQL')",
            name="ck_dataset_source_type",
        ),
        CheckConstraint(
            "status IN ('AVAILABLE', 'IMPORTING', 'REPLACING', 'CONNECTION_ERROR', "
            "'NEEDS_REPAIR', 'DELETED')",
            name="ck_dataset_status",
        ),
        Index("ix_dataset_owner_status_updated", "owner_id", "status", "updated_at"),
        Index("ix_dataset_datasource_id", "datasource_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    # RESTRICT prevents accidental datasource deletion while still referenced by datasets (P-09)
    datasource_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasource.id", ondelete="RESTRICT"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    active_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "dataset_version.id",
            name="fk_dataset_active_version_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    schema_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    semantic_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Shanghai", server_default="Asia/Shanghai"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="AVAILABLE", server_default="AVAILABLE"
    )
    import_summary_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class DatasetVersion(Base):
    """Copy-on-Write physical table version for Excel/CSV datasets (D-02 / P-08)."""

    __tablename__ = "dataset_version"
    __table_args__ = (
        CheckConstraint(
            "status IN ('STAGING', 'ACTIVE', 'RETIRED', 'FAILED', 'CLEANED')",
            name="ck_dataset_version_status",
        ),
        UniqueConstraint("dataset_id", "revision", name="uq_dataset_version_dataset_revision"),
        Index("ix_dataset_version_dataset_status", "dataset_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    physical_schema: Mapped[str] = mapped_column(
        String(64), nullable=False, default="imported", server_default="imported"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="STAGING", server_default="STAGING"
    )
    source_object_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    tables_manifest_json: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    skipped_empty_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    committed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DatasetVersionRef(Base):
    """Query lease binding an active query attempt to a specific DatasetVersion (P-08 / AC-56)."""

    __tablename__ = "dataset_version_ref"
    __table_args__ = (
        Index("ix_dataset_version_ref_active", "version_id", "released_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_version.id", ondelete="CASCADE"),
        nullable=False,
    )
    query_attempt_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DatasetTable(Base):
    """Authorized table, view, or imported sheet belonging to a Dataset."""

    __tablename__ = "dataset_table"
    __table_args__ = (
        CheckConstraint(
            "object_type IN ('SHEET', 'TABLE', 'VIEW')",
            name="ck_dataset_table_object_type",
        ),
        Index("ix_dataset_table_dataset_physical", "dataset_id", "physical_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_version.id", ondelete="SET NULL"),
        nullable=True,
    )
    physical_schema: Mapped[str] = mapped_column(String(128), nullable=False)
    physical_name: Mapped[str] = mapped_column(String(128), nullable=False)
    logical_name: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    object_type: Mapped[str] = mapped_column(String(16), nullable=False)
    row_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    active_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class DatasetField(Base):
    """Column metadata, query permission gate, and semantic status for a DatasetTable."""

    __tablename__ = "dataset_field"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_dataset_field_status",
        ),
        Index("ix_dataset_field_table_physical", "table_id", "physical_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_table.id", ondelete="CASCADE"),
        nullable=False,
    )
    physical_name: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    data_type: Mapped[str] = mapped_column(String(64), nullable=False)
    nullable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    business_description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    is_query_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    sensitive_risk_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    metadata_json: Mapped[Optional[dict[str, Any]]] = mapped_column(_JSON_VARIANT, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

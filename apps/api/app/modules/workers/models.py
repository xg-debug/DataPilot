from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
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


class BackgroundTask(Base):
    """Authoritative PostgreSQL background job record (SDD V1.2 §3.3 / §9, D-05)."""

    __tablename__ = "background_task"
    __table_args__ = (
        CheckConstraint(
            "task_type IN ('IMPORT_DATASET', 'REPLACE_DATASET', 'REFRESH_SCHEMA', "
            "'BUILD_EMBEDDINGS', 'EXPORT_RESULT', 'CLEANUP_DATASET')",
            name="ck_background_task_type",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="ck_background_task_status",
        ),
        CheckConstraint("progress >= 0 AND progress <= 100", name="ck_background_task_progress"),
        Index("ix_background_task_owner_status_created", "owner_id", "status", "created_at"),
        UniqueConstraint(
            "owner_id",
            "task_type",
            "idempotency_key",
            name="uq_background_task_owner_type_idempotency",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid(as_uuid=True), nullable=True)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="QUEUED",
        server_default="QUEUED",
    )
    progress: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    stage_message: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payload_json: Mapped[Optional[dict[str, Any]]] = mapped_column(_JSON_VARIANT, nullable=True)
    result_json: Mapped[Optional[dict[str, Any]]] = mapped_column(_JSON_VARIANT, nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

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
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.datasets import models as _dataset_models  # noqa: F401
from app.modules.identity import models as _identity_models  # noqa: F401
from app.modules.query import models as _query_models  # noqa: F401

_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")


class SavedAnalysis(Base):
    """Independent user analysis asset; duplicate titles allowed without unique constraint (P-07/D-08)."""

    __tablename__ = "saved_analysis"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'NEEDS_REPAIR', 'DATASET_DELETED', 'DELETED')",
            name="ck_saved_analysis_status",
        ),
        CheckConstraint(
            "last_run_status IN ('SUCCEEDED', 'FAILED')",
            name="ck_saved_analysis_last_run_status",
        ),
        Index("ix_saved_analysis_owner_status_updated", "owner_id", "status", "updated_at"),
        Index("ix_saved_analysis_dataset", "dataset_id"),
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
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    plan_json: Mapped[dict[str, Any]] = mapped_column(_JSON_VARIANT, nullable=False, default=dict)
    dependency_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict
    )
    latest_result_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_result.id", ondelete="SET NULL"),
        nullable=True,
    )
    latest_snapshot_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    last_success_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="SUCCEEDED", server_default="SUCCEEDED"
    )
    last_run_error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_run_error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

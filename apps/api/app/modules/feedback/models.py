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


class QueryFeedback(Base):
    """Three-state query error feedback with resolution audit and reopen history (P-06 / AC-54)."""

    __tablename__ = "query_feedback"
    __table_args__ = (
        CheckConstraint(
            "feedback_type IN ('accurate', 'inaccurate')",
            name="ck_query_feedback_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'RESOLVED', 'CLOSED')",
            name="ck_query_feedback_status",
        ),
        CheckConstraint(
            "resolution_type IS NULL OR resolution_type IN ('FIXED', 'NO_FIX_NEEDED')",
            name="ck_query_feedback_resolution_type",
        ),
        Index("ix_query_feedback_dataset_status", "dataset_id", "status", "created_at"),
        Index("ix_query_feedback_owner_status", "owner_id", "status"),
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
    session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_session.id", ondelete="SET NULL"),
        nullable=True,
    )
    turn_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_turn.id", ondelete="SET NULL"),
        nullable=True,
    )
    execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_execution.id", ondelete="SET NULL"),
        nullable=True,
    )
    plan_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_plan_version.id", ondelete="SET NULL"),
        nullable=True,
    )
    feedback_type: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING", server_default="PENDING"
    )
    resolution_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reopened_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    history_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from fastapi import status
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.security import ensure_utc
from app.modules.datasets.models import Dataset, DatasetVersion, DatasetVersionRef
from app.modules.datasets.physical_store import drop_physical_tables


def acquire_version_lease(
    db: Session,
    dataset_id: uuid.UUID,
    query_attempt_id: uuid.UUID,
    ttl_seconds: Optional[int] = None,
) -> Tuple[DatasetVersion, DatasetVersionRef]:
    """Bind an in-flight query attempt to the dataset's current ACTIVE physical version (P-08)."""
    dataset = db.scalar(
        select(Dataset).where(
            Dataset.id == dataset_id,
            Dataset.status != "DELETED",
        )
    )
    if dataset is None or dataset.active_version_id is None:
        raise AppError(
            code=ErrorCode.DATASET_VERSION_UNAVAILABLE,
            message="数据集当前没有可用的物理数据版本。",
            status_code=status.HTTP_409_CONFLICT,
        )

    version = db.scalar(
        select(DatasetVersion).where(
            DatasetVersion.id == dataset.active_version_id,
            DatasetVersion.status == "ACTIVE",
        )
    )
    if version is None:
        raise AppError(
            code=ErrorCode.DATASET_VERSION_UNAVAILABLE,
            message="数据集当前版本不可用，请稍后重试。",
            status_code=status.HTTP_409_CONFLICT,
        )

    cfg = get_settings()
    ttl = max(1, ttl_seconds if ttl_seconds is not None else cfg.dataset_version_lease_ttl_seconds)
    now = datetime.now(timezone.utc)
    lease = DatasetVersionRef(
        id=uuid.uuid4(),
        version_id=version.id,
        query_attempt_id=query_attempt_id,
        expires_at=now + timedelta(seconds=ttl),
    )
    db.add(lease)
    db.commit()
    db.refresh(lease)
    return version, lease


def release_version_lease(db: Session, lease_id: uuid.UUID) -> None:
    """Release an active version lease once the query completes, fails, or cancels."""
    lease = db.scalar(select(DatasetVersionRef).where(DatasetVersionRef.id == lease_id))
    if lease is None or lease.released_at is not None:
        return
    lease.released_at = datetime.now(timezone.utc)
    db.commit()


def count_active_leases(db: Session, version_id: uuid.UUID) -> int:
    """Count non-released, unexpired leases referencing a DatasetVersion."""
    now = datetime.now(timezone.utc)
    unreleased = db.scalars(
        select(DatasetVersionRef).where(
            DatasetVersionRef.version_id == version_id,
            DatasetVersionRef.released_at.is_(None),
        )
    ).all()
    return sum(1 for ref in unreleased if ensure_utc(ref.expires_at) > now)


def reclaim_retired_versions(
    db: Session,
    engine: Engine,
    *,
    dataset_id: Optional[uuid.UUID] = None,
    grace_seconds: Optional[int] = None,
) -> List[uuid.UUID]:
    """Safely drop physical tables for retired versions with zero active leases (P-08 / AC-56)."""
    cfg = get_settings()
    grace = max(
        0, grace_seconds if grace_seconds is not None else cfg.dataset_version_grace_seconds
    )
    now = datetime.now(timezone.utc)

    stmt = select(DatasetVersion).where(DatasetVersion.status == "RETIRED")
    if dataset_id is not None:
        stmt = stmt.where(DatasetVersion.dataset_id == dataset_id)

    retired_versions = db.scalars(stmt).all()
    reclaimed: List[uuid.UUID] = []

    for version in retired_versions:
        if count_active_leases(db, version.id) > 0:
            continue
        if version.retired_at is not None and grace > 0:
            elapsed = (now - ensure_utc(version.retired_at)).total_seconds()
            if elapsed < grace:
                continue

        drop_physical_tables(engine, manifest_entries=version.tables_manifest_json or [])
        version.status = "CLEANED"
        db.commit()
        reclaimed.append(version.id)

    return reclaimed

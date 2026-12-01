from __future__ import annotations

from typing import Annotated, Any, Dict, List

from fastapi import APIRouter, Depends
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.analysis.models import SavedAnalysis
from app.modules.datasets.models import Dataset
from app.modules.feedback.models import QueryFeedback
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("/summary")
def get_workspace_summary(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Return user's recent datasets, saved analyses, and pending items (FR-09)."""
    datasets = db.scalars(
        select(Dataset)
        .where(
            Dataset.owner_id == current_user.id,
            Dataset.status != "DELETED",
            Dataset.deleted_at.is_(None),
        )
        .order_by(desc(Dataset.updated_at))
        .limit(8)
    ).all()

    analyses = db.scalars(
        select(SavedAnalysis)
        .where(
            SavedAnalysis.owner_id == current_user.id,
            SavedAnalysis.status != "DELETED",
            SavedAnalysis.deleted_at.is_(None),
        )
        .order_by(desc(SavedAnalysis.updated_at))
        .limit(8)
    ).all()

    pending_feedback = db.scalars(
        select(QueryFeedback)
        .where(
            QueryFeedback.owner_id == current_user.id,
            QueryFeedback.status == "PENDING",
        )
        .order_by(desc(QueryFeedback.created_at))
        .limit(10)
    ).all()

    pending_items: List[Dict[str, Any]] = []
    for ds in datasets:
        if ds.status == "NEEDS_REPAIR":
            pending_items.append(
                {
                    "kind": "DATASET_NEEDS_REPAIR",
                    "id": str(ds.id),
                    "title": f"数据集「{ds.name}」结构变更待修复",
                    "status": ds.status,
                }
            )
    for an in analyses:
        if an.status in {"NEEDS_REPAIR", "DATASET_DELETED"}:
            pending_items.append(
                {
                    "kind": f"ANALYSIS_{an.status}",
                    "id": str(an.id),
                    "title": f"分析「{an.title}」需处理 ({an.status})",
                    "status": an.status,
                }
            )
    for fb in pending_feedback:
        pending_items.append(
            {
                "kind": "FEEDBACK_PENDING",
                "id": str(fb.id),
                "title": f"待处理纠错反馈 ({fb.reason_type or fb.feedback_type})",
                "status": fb.status,
            }
        )

    return {
        "user_id": str(current_user.id),
        "recent_datasets": [
            {
                "id": str(d.id),
                "name": d.name,
                "source_type": d.source_type,
                "status": d.status,
                "updated_at": d.updated_at.isoformat(),
            }
            for d in datasets
        ],
        "recent_analyses": [
            {
                "id": str(a.id),
                "name": a.title,
                "dataset_id": str(a.dataset_id) if a.dataset_id else None,
                "status": a.status,
                "last_run_status": a.last_run_status,
                "last_success_at": a.last_success_at.isoformat() if a.last_success_at else None,
                "updated_at": a.updated_at.isoformat(),
            }
            for a in analyses
        ],
        "pending_items": pending_items,
    }

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("/summary")
async def get_workspace_summary(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
) -> dict:
    """Return user's recent datasets, saved analyses, and pending items (FR-09)."""
    return {
        "user_id": str(current_user.id),
        "recent_datasets": [],
        "recent_analyses": [],
        "pending_items": [],
    }

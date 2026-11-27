from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import AppError, ErrorCode
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.workers.models import BackgroundTask

router = APIRouter(prefix="/tasks", tags=["workers"])


@router.get("/{task_id}")
async def get_task_status(
    task_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Read authoritative background task status from PostgreSQL with strict owner isolation (D-05 / AC-02)."""
    try:
        parsed_task_id = uuid.UUID(task_id)
    except ValueError as exc:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="后台任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    task = db.scalar(
        select(BackgroundTask).where(
            BackgroundTask.id == parsed_task_id,
            BackgroundTask.owner_id == current_user.id,
        )
    )
    if task is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="后台任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    return {
        "id": str(task.id),
        "owner_id": str(task.owner_id),
        "dataset_id": str(task.dataset_id) if task.dataset_id else None,
        "task_type": task.task_type,
        "status": task.status,
        "progress": task.progress,
        "stage_message": task.stage_message,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "result_json": task.result_json,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


@router.get("/{task_id}/events")
async def stream_task_events(
    task_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Stream Redis Streams incremental progress events after checking ownership (D-05)."""
    try:
        parsed_task_id = uuid.UUID(task_id)
    except ValueError as exc:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="后台任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    task = db.scalar(
        select(BackgroundTask).where(
            BackgroundTask.id == parsed_task_id,
            BackgroundTask.owner_id == current_user.id,
        )
    )
    if task is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="后台任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P1-07 Redis Streams SSE pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"task_id": task_id},
    )

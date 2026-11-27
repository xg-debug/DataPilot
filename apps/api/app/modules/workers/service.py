from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import status
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.workers.events import TaskEventBus
from app.modules.workers.models import BackgroundTask

TERMINAL_TASK_STATUSES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})


def serialize_task(task: BackgroundTask) -> Dict[str, Any]:
    """Serialize BackgroundTask row into canonical API/SSE payload."""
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


def _publish_task_event(event_bus: TaskEventBus, task: BackgroundTask) -> None:
    payload = serialize_task(task)
    payload["event_at"] = datetime.now(timezone.utc).isoformat()
    event_bus.publish(str(task.id), payload)


def create_background_task(
    db: Session,
    event_bus: TaskEventBus,
    *,
    owner_id: uuid.UUID,
    task_type: str,
    dataset_id: Optional[uuid.UUID] = None,
    payload_json: Optional[Dict[str, Any]] = None,
    idempotency_key: Optional[str] = None,
    stage_message: Optional[str] = "任务已入队，等待 Worker 调度",
) -> Tuple[BackgroundTask, bool]:
    """Persist a QUEUED background task with optional idempotency deduplication."""
    if idempotency_key:
        existing = db.scalar(
            select(BackgroundTask).where(
                BackgroundTask.owner_id == owner_id,
                BackgroundTask.task_type == task_type,
                BackgroundTask.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return existing, False

    task = BackgroundTask(
        id=uuid.uuid4(),
        owner_id=owner_id,
        dataset_id=dataset_id,
        task_type=task_type,
        status="QUEUED",
        progress=0,
        stage_message=stage_message,
        payload_json=payload_json,
        idempotency_key=idempotency_key,
    )
    db.add(task)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(
                select(BackgroundTask).where(
                    BackgroundTask.owner_id == owner_id,
                    BackgroundTask.task_type == task_type,
                    BackgroundTask.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                return existing, False
        raise
    db.refresh(task)
    _publish_task_event(event_bus, task)
    return task, True


def update_task_progress(
    db: Session,
    event_bus: TaskEventBus,
    task_id: uuid.UUID,
    *,
    status_value: str,
    progress: int,
    stage_message: Optional[str] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    result_json: Optional[Dict[str, Any]] = None,
) -> Optional[BackgroundTask]:
    """Persist task state to PostgreSQL first, then push an incremental Redis Streams event."""
    task = db.scalar(select(BackgroundTask).where(BackgroundTask.id == task_id))
    if task is None:
        return None
    if task.status == "CANCELLED" and status_value != "CANCELLED":
        return task

    task.status = status_value
    task.progress = max(0, min(100, int(progress)))
    if stage_message is not None:
        task.stage_message = stage_message
    if error_code is not None:
        task.error_code = error_code
    if error_message is not None:
        task.error_message = error_message
    if result_json is not None:
        task.result_json = result_json
    task.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(task)
    _publish_task_event(event_bus, task)
    return task


def list_user_tasks(
    db: Session,
    owner_id: uuid.UUID,
    *,
    status_filter: Optional[str] = None,
    limit: int = 50,
) -> List[BackgroundTask]:
    stmt = select(BackgroundTask).where(BackgroundTask.owner_id == owner_id)
    if status_filter:
        stmt = stmt.where(BackgroundTask.status == status_filter)
    stmt = stmt.order_by(desc(BackgroundTask.created_at)).limit(max(1, min(limit, 100)))
    return list(db.scalars(stmt).all())


def get_user_task(
    db: Session,
    owner_id: uuid.UUID,
    task_id: str,
) -> BackgroundTask:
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
            BackgroundTask.owner_id == owner_id,
        )
    )
    if task is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="后台任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return task


def cancel_user_task(
    db: Session,
    event_bus: TaskEventBus,
    owner_id: uuid.UUID,
    task_id: str,
) -> BackgroundTask:
    task = get_user_task(db, owner_id, task_id)
    if task.status in TERMINAL_TASK_STATUSES:
        return task

    task.status = "CANCELLED"
    task.stage_message = "任务已由用户取消"
    task.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(task)
    _publish_task_event(event_bus, task)
    return task

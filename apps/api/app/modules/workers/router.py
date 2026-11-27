from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Annotated, Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.workers.events import TaskEventBus, get_task_event_bus
from app.modules.workers.service import (
    TERMINAL_TASK_STATUSES,
    cancel_user_task,
    get_user_task,
    list_user_tasks,
    serialize_task,
)

router = APIRouter(prefix="/tasks", tags=["workers"])


def _format_sse(event_name: str, data: Dict[str, Any], event_id: Optional[str] = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


@router.get("")
async def list_tasks(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[Optional[str], Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    """List current user's persisted background tasks ordered newest first."""
    tasks = list_user_tasks(db, current_user.id, status_filter=status_filter, limit=limit)
    return {"items": [serialize_task(task) for task in tasks], "total": len(tasks)}


@router.get("/{task_id}")
async def get_task_status(
    task_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Read authoritative background task status from PostgreSQL with strict owner isolation (D-05 / AC-02)."""
    task = get_user_task(db, current_user.id, task_id)
    return serialize_task(task)


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
) -> dict:
    """Idempotently cancel an owned background task and emit a terminal stream event."""
    task = cancel_user_task(db, event_bus, current_user.id, task_id)
    return serialize_task(task)


@router.get("/{task_id}/events")
async def stream_task_events(
    task_id: str,
    request: Request,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
    settings: Annotated[Settings, Depends(get_settings)],
    last_event_id_query: Annotated[Optional[str], Query(alias="last_event_id")] = None,
    last_event_id_header: Annotated[Optional[str], Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Stream Redis Streams progress events with DB authoritative recovery on reconnect (D-05 / AC-37)."""
    initial_task = get_user_task(db, current_user.id, task_id)
    initial_payload = serialize_task(initial_task)
    cursor = last_event_id_query or last_event_id_header or "0-0"
    poll_ms = max(20, int(settings.task_sse_poll_ms))
    owner_id = current_user.id

    async def event_generator() -> AsyncGenerator[str, None]:
        nonlocal cursor
        yield _format_sse("snapshot", initial_payload)

        if initial_payload["status"] in TERMINAL_TASK_STATUSES:
            yield _format_sse("done", initial_payload)
            return

        while True:
            if await request.is_disconnected():
                break

            entries = await asyncio.to_thread(
                event_bus.read_events,
                str(initial_task.id),
                cursor,
                poll_ms,
                50,
            )

            saw_terminal = False
            for entry_id, event_data in entries:
                cursor = entry_id
                yield _format_sse("progress", event_data, event_id=entry_id)
                if event_data.get("status") in TERMINAL_TASK_STATUSES:
                    saw_terminal = True

            # Refresh authoritative DB snapshot so cold-recovery or missed stream events always converge
            db.rollback()
            db.expire_all()
            latest_task = get_user_task(db, owner_id, task_id)
            latest_payload = serialize_task(latest_task)

            if saw_terminal or latest_payload["status"] in TERMINAL_TASK_STATUSES:
                yield _format_sse("snapshot", latest_payload)
                yield _format_sse("done", latest_payload)
                break

            if not entries:
                yield ": keep-alive\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

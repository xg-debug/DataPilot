from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.storage import ObjectStorage, get_object_storage
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.query.concurrency import QueryConcurrencyManager, get_concurrency_manager
from app.modules.query.execution.executor import MySQLQueryRunner, get_mysql_query_runner
from app.modules.query.exports import create_export_job, get_export_job, list_export_jobs
from app.modules.query.generators.s1_direct import LLMClient, get_llm_client
from app.modules.query.schemas import (
    ClarifyRequest,
    ExportRequest,
    QueryStreamRequest,
    SessionCreateRequest,
)
from app.modules.query.streaming.service import (
    cancel_query,
    create_session,
    delete_session,
    get_result_detail,
    get_result_rows,
    get_result_sql,
    get_session_detail,
    get_turn_trace,
    list_sessions,
    list_turn_plan_versions,
    prepare_and_stream_clarification,
    prepare_and_stream_query,
)
from app.modules.workers.events import TaskEventBus, get_task_event_bus

router = APIRouter(tags=["query"], dependencies=[Depends(get_current_active_user)])


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
def create_query_session(
    payload: SessionCreateRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return create_session(db, owner_id=current_user.id, payload=payload)


@router.get("/sessions")
def list_query_sessions(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return {"items": list_sessions(db, owner_id=current_user.id)}


@router.get("/sessions/{session_id}")
def get_query_session(
    session_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return get_session_detail(db, owner_id=current_user.id, session_id=session_id)


@router.get("/sessions/{session_id}/turns/{turn_id}/plans")
def get_turn_plan_versions(
    session_id: str,
    turn_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return list_turn_plan_versions(
        db,
        owner_id=current_user.id,
        session_id=session_id,
        turn_id=turn_id,
    )


@router.delete("/sessions/{session_id}")
def delete_query_session(
    session_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    concurrency: Annotated[QueryConcurrencyManager, Depends(get_concurrency_manager)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> dict:
    return delete_session(
        db,
        owner_id=current_user.id,
        session_id=session_id,
        concurrency=concurrency,
        storage=storage,
    )


@router.post("/query/stream")
def stream_query(
    payload: QueryStreamRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    llm_client: Annotated[LLMClient, Depends(get_llm_client)],
    mysql_runner: Annotated[MySQLQueryRunner, Depends(get_mysql_query_runner)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    concurrency: Annotated[QueryConcurrencyManager, Depends(get_concurrency_manager)],
) -> StreamingResponse:
    return prepare_and_stream_query(
        db,
        owner_id=current_user.id,
        payload=payload,
        llm_client=llm_client,
        mysql_runner=mysql_runner,
        storage=storage,
        concurrency=concurrency,
    )


@router.post("/query/{query_id}/clarify")
def clarify_query(
    query_id: str,
    payload: ClarifyRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    llm_client: Annotated[LLMClient, Depends(get_llm_client)],
    mysql_runner: Annotated[MySQLQueryRunner, Depends(get_mysql_query_runner)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    concurrency: Annotated[QueryConcurrencyManager, Depends(get_concurrency_manager)],
) -> StreamingResponse:
    return prepare_and_stream_clarification(
        db,
        owner_id=current_user.id,
        query_id=query_id,
        payload=payload,
        llm_client=llm_client,
        mysql_runner=mysql_runner,
        storage=storage,
        concurrency=concurrency,
    )


@router.post("/query/{query_id}/cancel")
def cancel_query_endpoint(
    query_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    concurrency: Annotated[QueryConcurrencyManager, Depends(get_concurrency_manager)],
) -> dict:
    return cancel_query(db, owner_id=current_user.id, query_id=query_id, concurrency=concurrency)


@router.get("/query/turns/{turn_id}/trace")
def get_query_turn_trace_endpoint(
    turn_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Return owner-scoped end-to-end QueryTrace (D-14 / AC-60)."""
    return get_turn_trace(db, owner_id=current_user.id, turn_id=turn_id)


@router.get("/results/{result_id}")
def get_result_endpoint(
    result_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return get_result_detail(db, owner_id=current_user.id, result_id=result_id)


@router.get("/results/{result_id}/rows")
def get_result_rows_endpoint(
    result_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> dict:
    return get_result_rows(
        db,
        owner_id=current_user.id,
        result_id=result_id,
        offset=offset,
        limit=limit,
        storage=storage,
    )


@router.get("/results/{result_id}/sql")
def get_result_sql_endpoint(
    result_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return get_result_sql(db, owner_id=current_user.id, result_id=result_id)


@router.post("/results/{result_id}/export", status_code=status.HTTP_201_CREATED)
def export_result(
    result_id: str,
    payload: ExportRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    mysql_runner: Annotated[MySQLQueryRunner, Depends(get_mysql_query_runner)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
) -> dict:
    return create_export_job(
        db,
        owner_id=current_user.id,
        result_id=result_id,
        payload=payload,
        mysql_runner=mysql_runner,
        storage=storage,
        event_bus=event_bus,
    )


@router.get("/exports")
def list_exports(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = list_export_jobs(db, owner_id=current_user.id)
    return {"items": items, "total": len(items)}


@router.get("/exports/{export_id}")
def get_export(
    export_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return get_export_job(db, owner_id=current_user.id, export_id=export_id)

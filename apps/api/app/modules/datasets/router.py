from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.storage import ObjectStorage, get_object_storage
from app.modules.datasets import service
from app.modules.datasets.models import Dataset
from app.modules.datasets.mysql_inspector import MySQLInspector, get_mysql_inspector
from app.modules.datasets.schemas import (
    AddMysqlTablesRequest,
    DatasetCreateRequest,
    DatasourceCreateRequest,
    DatasourceTestRequest,
)
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.workers.events import TaskEventBus, get_task_event_bus
from app.modules.workers.tasks import import_dataset_task, replace_dataset_task

router = APIRouter(tags=["datasets"], dependencies=[Depends(get_current_active_user)])


@router.get("/datasources")
async def list_datasources(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """List user's MySQL connections without leaking encrypted credentials (P-09)."""
    items = service.list_datasources(db, current_user.id)
    return {"items": items, "total": len(items)}


@router.post("/datasources/test")
async def test_datasource(
    payload: DatasourceTestRequest,
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
) -> dict:
    """Validate SSRF rules and test read-only MySQL connectivity (P2-03)."""
    return inspector.test_connection(
        host=payload.host,
        port=payload.port,
        database=payload.database,
        username=payload.username,
        password=payload.password,
    )


@router.post("/datasources", status_code=status.HTTP_201_CREATED)
async def create_datasource(
    payload: DatasourceCreateRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Test read-only MySQL connection and persist Fernet-encrypted credentials (P2-03 / P-09)."""
    return service.create_datasource(
        db,
        owner_id=current_user.id,
        payload=payload,
        inspector=inspector,
        settings=settings,
    )


@router.delete("/datasources/{datasource_id}")
async def delete_datasource(
    datasource_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Delete datasource only when referencing dataset count == 0 (P-09 / AC-57)."""
    return service.delete_datasource(db, owner_id=current_user.id, datasource_id=datasource_id)


@router.get("/datasources/{datasource_id}/tables")
async def list_datasource_tables(
    datasource_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Discover readable tables and columns for an owned MySQL datasource."""
    return service.list_datasource_tables(
        db,
        owner_id=current_user.id,
        datasource_id=datasource_id,
        inspector=inspector,
        settings=settings,
    )


@router.get("/datasets")
async def list_datasets(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """List current user's non-deleted datasets."""
    datasets = db.scalars(
        select(Dataset)
        .where(
            Dataset.owner_id == current_user.id,
            Dataset.status != "DELETED",
        )
        .order_by(desc(Dataset.updated_at))
    ).all()
    items = [service.serialize_dataset_summary(db, ds) for ds in datasets]
    return {"items": items, "total": len(items)}


@router.post("/datasets/preview")
async def preview_dataset_file(
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
    csv_encoding: Annotated[Optional[str], Form()] = None,
    selected_sheets: Annotated[Optional[str], Form()] = None,
    column_types: Annotated[Optional[str], Form()] = None,
) -> dict:
    """Preview Excel/CSV sheets, hidden status, encoding, inferred types, and validation issues."""
    raw_bytes = await file.read(max(1, settings.upload_max_mb) * 1024 * 1024 + 1)
    return service.preview_uploaded_file(
        filename=file.filename or "",
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets_raw=selected_sheets,
        column_types_raw=column_types,
        settings=settings,
    )


@router.post("/datasets/import", status_code=status.HTTP_201_CREATED)
async def import_dataset(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
    name: Annotated[str, Form(...)],
    description: Annotated[str, Form()] = "",
    timezone: Annotated[str, Form()] = "Asia/Shanghai",
    csv_encoding: Annotated[Optional[str], Form()] = None,
    selected_sheets: Annotated[Optional[str], Form()] = None,
    column_types: Annotated[Optional[str], Form()] = None,
    async_mode: Annotated[bool, Form()] = False,
):
    """Strictly validate and import Excel (.xlsx) or CSV into versioned physical tables (P2-01 / P7-07)."""
    raw_bytes = await file.read(max(1, settings.upload_max_mb) * 1024 * 1024 + 1)
    if async_mode:
        queued = service.enqueue_async_file_import(
            db,
            owner_id=current_user.id,
            name=name,
            description=description,
            timezone_name=timezone,
            filename=file.filename or "",
            raw_bytes=raw_bytes,
            content_type=file.content_type or "application/octet-stream",
            csv_encoding=csv_encoding,
            selected_sheets_raw=selected_sheets,
            column_types_raw=column_types,
            storage=storage,
            event_bus=event_bus,
            settings=settings,
        )
        import_dataset_task.delay(queued["task_id"], "")
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=queued)

    return service.import_file_dataset(
        db,
        owner_id=current_user.id,
        name=name,
        description=description,
        timezone_name=timezone,
        filename=file.filename or "",
        raw_bytes=raw_bytes,
        content_type=file.content_type or "application/octet-stream",
        csv_encoding=csv_encoding,
        selected_sheets_raw=selected_sheets,
        column_types_raw=column_types,
        storage=storage,
        event_bus=event_bus,
        settings=settings,
    )


@router.post("/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(
    payload: DatasetCreateRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Create a MySQL dataset bound strictly to explicitly authorized tables/views (P2-03)."""
    return service.create_mysql_dataset(
        db,
        owner_id=current_user.id,
        payload=payload,
        inspector=inspector,
        settings=settings,
    )


@router.post("/datasets/{dataset_id}/tables")
def add_mysql_tables(
    dataset_id: str,
    payload: AddMysqlTablesRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    return service.add_mysql_tables(
        db, owner_id=current_user.id, dataset_id=dataset_id,
        selected_tables=payload.selected_tables, inspector=inspector, settings=settings,
    )


@router.get("/datasets/{dataset_id}")
async def get_dataset_detail(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Fetch owned dataset detail, active version label, tables, and fields."""
    dataset = service.get_owned_dataset(db, current_user.id, dataset_id)
    return service.serialize_dataset_detail(db, dataset)


@router.get("/datasets/{dataset_id}/schema")
async def get_dataset_schema(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Fetch owned dataset schema tables and fields."""
    dataset = service.get_owned_dataset(db, current_user.id, dataset_id)
    return service.serialize_dataset_detail(db, dataset)


@router.post("/datasets/{dataset_id}/replace")
async def replace_dataset(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
    csv_encoding: Annotated[Optional[str], Form()] = None,
    selected_sheets: Annotated[Optional[str], Form()] = None,
    column_types: Annotated[Optional[str], Form()] = None,
    async_mode: Annotated[bool, Form()] = False,
):
    """Copy-on-Write atomic Excel/CSV replacement with Schema Diff & lease protection (P2-02 / P7-07)."""
    raw_bytes = await file.read(max(1, settings.upload_max_mb) * 1024 * 1024 + 1)
    if async_mode:
        queued = service.enqueue_async_file_replace(
            db,
            owner_id=current_user.id,
            dataset_id=dataset_id,
            filename=file.filename or "",
            raw_bytes=raw_bytes,
            content_type=file.content_type or "application/octet-stream",
            csv_encoding=csv_encoding,
            selected_sheets_raw=selected_sheets,
            column_types_raw=column_types,
            storage=storage,
            event_bus=event_bus,
            settings=settings,
        )
        replace_dataset_task.delay(queued["task_id"], dataset_id)
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=queued)

    return service.replace_file_dataset(
        db,
        owner_id=current_user.id,
        dataset_id=dataset_id,
        filename=file.filename or "",
        raw_bytes=raw_bytes,
        content_type=file.content_type or "application/octet-stream",
        csv_encoding=csv_encoding,
        selected_sheets_raw=selected_sheets,
        column_types_raw=column_types,
        storage=storage,
        event_bus=event_bus,
        settings=settings,
    )


@router.post("/datasets/{dataset_id}/refresh")
async def refresh_dataset_schema(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    inspector: Annotated[MySQLInspector, Depends(get_mysql_inspector)],
    event_bus: Annotated[TaskEventBus, Depends(get_task_event_bus)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Read-only MySQL schema refresh & selective semantic invalidation (P2-03 / D-07)."""
    return service.refresh_mysql_dataset_schema(
        db,
        owner_id=current_user.id,
        dataset_id=dataset_id,
        inspector=inspector,
        event_bus=event_bus,
        settings=settings,
    )


@router.delete("/datasets/{dataset_id}")
async def delete_dataset(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> dict:
    """Delete dataset & clean physical tables/objects without cascading datasource deletion (P-09)."""
    return service.delete_dataset(
        db,
        owner_id=current_user.id,
        dataset_id=dataset_id,
        storage=storage,
    )

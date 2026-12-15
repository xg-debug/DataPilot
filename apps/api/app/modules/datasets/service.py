from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import status
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.storage import ObjectStorage, StorageObjectNotFoundError, build_owner_object_key
from app.modules.datasets.file_parser import (
    ColumnType,
    ParsedFileResult,
    ParsedTable,
    check_file_extension_and_size,
    detect_sensitive_reason,
    parse_file_strict,
    preview_file,
)
from app.modules.datasets.models import (
    Dataset,
    DatasetField,
    DatasetTable,
    DatasetVersion,
    Datasource,
)
from app.modules.datasets.mysql_inspector import (
    IntrospectedTable,
    MySQLInspector,
    foreign_key_groups,
    serialize_introspected_table,
)
from app.modules.datasets.physical_store import (
    drop_physical_tables,
    materialize_version_tables,
)
from app.modules.datasets.schema_diff import (
    SchemaFieldSpec,
    SchemaTableSpec,
    apply_schema_sync_and_invalidate,
)
from app.modules.datasets.schemas import DatasetCreateRequest, DatasourceCreateRequest, SourceKind
from app.modules.datasets.versioning import reclaim_retired_versions
from app.modules.semantics.models import TableRelation
from app.modules.workers.events import TaskEventBus
from app.modules.workers.models import BackgroundTask
from app.modules.workers.service import create_background_task, update_task_progress


def parse_uuid(raw_id: str, error_code: str = ErrorCode.NOT_FOUND, message: str = "资源不存在。") -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError as exc:
        raise AppError(
            code=error_code,
            message=message,
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc


def get_owned_dataset(db: Session, owner_id: uuid.UUID, dataset_id: str, *, lock: bool = False) -> Dataset:
    parsed_id = parse_uuid(dataset_id, ErrorCode.DATASET_NOT_FOUND, "数据集不存在。")
    stmt = select(Dataset).where(
        Dataset.id == parsed_id,
        Dataset.owner_id == owner_id,
        Dataset.status != "DELETED",
    )
    dataset = db.scalar(stmt.with_for_update() if lock else stmt)
    if dataset is None:
        raise AppError(
            code=ErrorCode.DATASET_NOT_FOUND,
            message="数据集不存在或已删除。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return dataset


def get_owned_datasource(db: Session, owner_id: uuid.UUID, datasource_id: str) -> Datasource:
    parsed_id = parse_uuid(datasource_id, ErrorCode.NOT_FOUND, "数据源连接不存在。")
    ds = db.scalar(
        select(Datasource).where(
            Datasource.id == parsed_id,
            Datasource.owner_id == owner_id,
        )
    )
    if ds is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="数据源连接不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return ds


def _count_referencing_datasets(db: Session, datasource_id: uuid.UUID) -> int:
    cnt = db.scalar(
        select(func.count(Dataset.id)).where(
            Dataset.datasource_id == datasource_id,
            Dataset.status != "DELETED",
        )
    )
    return int(cnt or 0)


def serialize_datasource(db: Session, ds: Datasource) -> Dict[str, Any]:
    return {
        "id": str(ds.id),
        "name": ds.name,
        "kind": ds.kind,
        "host": ds.host,
        "port": ds.port,
        "database": ds.database_name,
        "username": ds.username,
        "status": ds.status,
        "referencing_dataset_count": _count_referencing_datasets(db, ds.id),
        "last_checked_at": ds.last_checked_at.isoformat() if ds.last_checked_at else None,
        "created_at": ds.created_at.isoformat(),
        "updated_at": ds.updated_at.isoformat(),
    }


def serialize_dataset_summary(db: Session, dataset: Dataset) -> Dict[str, Any]:
    table_count = int(
        db.scalar(
            select(func.count(DatasetTable.id)).where(
                DatasetTable.dataset_id == dataset.id,
                DatasetTable.is_active.is_(True),
            )
        )
        or 0
    )
    active_version_label: Optional[str] = None
    if dataset.active_version_id is not None:
        version = db.scalar(
            select(DatasetVersion).where(DatasetVersion.id == dataset.active_version_id)
        )
        if version is not None:
            active_version_label = f"v{version.revision}"

    return {
        "id": str(dataset.id),
        "name": dataset.name,
        "description": dataset.description,
        "source_type": dataset.source_type,
        "datasource_id": str(dataset.datasource_id) if dataset.datasource_id else None,
        "active_version_id": str(dataset.active_version_id) if dataset.active_version_id else None,
        "active_version_label": active_version_label,
        "schema_revision": dataset.schema_revision,
        "semantic_revision": dataset.semantic_revision,
        "timezone": dataset.timezone,
        "status": dataset.status,
        "table_count": table_count,
        "import_summary": dataset.import_summary_json,
        "created_at": dataset.created_at.isoformat(),
        "updated_at": dataset.updated_at.isoformat(),
    }


def serialize_dataset_detail(db: Session, dataset: Dataset) -> Dict[str, Any]:
    summary = serialize_dataset_summary(db, dataset)
    tables = db.scalars(
        select(DatasetTable)
        .where(
            DatasetTable.dataset_id == dataset.id,
            DatasetTable.is_active.is_(True),
        )
        .order_by(DatasetTable.created_at)
    ).all()

    serialized_tables: List[Dict[str, Any]] = []
    for tbl in tables:
        fields = db.scalars(
            select(DatasetField)
            .where(
                DatasetField.table_id == tbl.id,
                DatasetField.is_active.is_(True),
            )
            .order_by(DatasetField.created_at)
        ).all()
        serialized_tables.append(
            {
                "id": str(tbl.id),
                "dataset_id": str(tbl.dataset_id),
                "version_id": str(tbl.version_id) if tbl.version_id else None,
                "physical_schema": tbl.physical_schema,
                "physical_name": tbl.physical_name,
                "logical_name": tbl.logical_name,
                "display_name": tbl.display_name,
                "object_type": tbl.object_type,
                "row_estimate": tbl.row_estimate,
                "comment": tbl.comment,
                "active_revision": tbl.active_revision,
                "fields": [
                    {
                        "id": str(f.id),
                        "table_id": str(f.table_id),
                        "physical_name": f.physical_name,
                        "display_name": f.display_name,
                        "data_type": f.data_type,
                        "nullable": f.nullable,
                        "comment": f.comment,
                        "business_description": f.business_description,
                        "is_query_allowed": f.is_query_allowed,
                        "sensitive_risk_reason": f.sensitive_risk_reason,
                        "status": f.status,
                    }
                    for f in fields
                ],
            }
        )

    summary["tables"] = serialized_tables
    return summary


def list_datasources(db: Session, owner_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = db.scalars(
        select(Datasource)
        .where(Datasource.owner_id == owner_id)
        .order_by(desc(Datasource.updated_at))
    ).all()
    return [serialize_datasource(db, ds) for ds in rows]


def create_datasource(
    db: Session,
    *,
    owner_id: uuid.UUID,
    payload: DatasourceCreateRequest,
    inspector: MySQLInspector,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    cfg = settings or get_settings()
    test_result = inspector.test_connection(
        host=payload.host,
        port=payload.port,
        database=payload.database,
        username=payload.username,
        password=payload.password,
    )
    now = datetime.now(timezone.utc)
    ds = Datasource(
        id=uuid.uuid4(),
        owner_id=owner_id,
        kind="MYSQL",
        name=payload.name.strip(),
        host=payload.host.strip(),
        port=payload.port,
        database_name=payload.database.strip(),
        username=payload.username.strip(),
        config_ciphertext=encrypt_secret(payload.password, cfg),
        status="CONNECTED",
        last_checked_at=now,
    )
    db.add(ds)
    db.commit()
    db.refresh(ds)
    out = serialize_datasource(db, ds)
    out["available_tables"] = test_result.get("available_tables", [])
    return out


def delete_datasource(db: Session, *, owner_id: uuid.UUID, datasource_id: str) -> Dict[str, Any]:
    """Delete a MySQL datasource ONLY when zero non-deleted datasets reference it (P-09 / AC-57)."""
    parsed_id = parse_uuid(datasource_id, ErrorCode.NOT_FOUND, "数据源连接不存在。")
    stmt = select(Datasource).where(
        Datasource.id == parsed_id,
        Datasource.owner_id == owner_id,
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    ds = db.scalar(stmt)
    if ds is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="数据源连接不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    ref_count = _count_referencing_datasets(db, ds.id)
    if ref_count > 0:
        raise AppError(
            code=ErrorCode.DATASOURCE_IN_USE,
            message=f"该 MySQL 连接仍被 {ref_count} 个数据集引用，请先解除引用或删除关联数据集后再删连接。",
            status_code=status.HTTP_409_CONFLICT,
            details={"datasource_id": str(ds.id), "referencing_dataset_count": ref_count},
        )

    db.delete(ds)
    db.commit()
    return {"deleted": True, "datasource_id": str(parsed_id)}


def list_datasource_tables(
    db: Session,
    *,
    owner_id: uuid.UUID,
    datasource_id: str,
    inspector: MySQLInspector,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Introspect live tables and columns for an existing owned MySQL datasource."""
    ds = get_owned_datasource(db, owner_id, datasource_id)
    password = decrypt_secret(ds.config_ciphertext, settings or get_settings())
    try:
        tables = inspector.introspect_schema(
            host=ds.host,
            port=ds.port,
            database=ds.database_name,
            username=ds.username,
            password=password,
        )
    except AppError:
        ds.status = "ERROR"
        ds.last_checked_at = datetime.now(timezone.utc)
        db.commit()
        raise

    ds.status = "CONNECTED"
    ds.last_checked_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "datasource_id": str(ds.id),
        "database": ds.database_name,
        "items": [serialize_introspected_table(t) for t in tables],
    }


def _parse_json_list_param(raw: Optional[str]) -> Optional[List[str]]:
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(parsed, list):
        return [str(item) for item in parsed]
    return None


def _parse_json_dict_param(raw: Optional[str]) -> Optional[Dict[str, ColumnType]]:
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="column_types 参数必须为合法 JSON 对象。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from exc
    if not isinstance(parsed, dict):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="column_types 参数必须为列名到目标类型的映射。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return {str(k): str(v).upper() for k, v in parsed.items()}  # type: ignore[misc]


def preview_uploaded_file(
    *,
    filename: str,
    raw_bytes: bytes,
    csv_encoding: Optional[str] = None,
    selected_sheets_raw: Optional[str] = None,
    column_types_raw: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    res = preview_file(
        filename=filename,
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets=_parse_json_list_param(selected_sheets_raw),
        column_types=_parse_json_dict_param(column_types_raw),
        settings=settings,
    )
    return {
        "source_type": res.source_type,
        "detected_encoding": res.detected_encoding,
        "sheets": [
            {
                "name": s.name,
                "hidden": s.hidden,
                "selected_by_default": s.selected_by_default,
                "row_estimate": s.row_estimate,
                "column_count": s.column_count,
                "skipped_empty_rows": s.skipped_empty_rows,
                "columns": s.columns,
                "sample_rows": s.sample_rows,
            }
            for s in res.sheets
        ],
        "issues": [issue.to_dict() for issue in res.issues],
    }


def _column_profile(table: ParsedTable, name: str, dtype: str) -> dict:
    # Bound memory and never persist example values from customer records.
    sample = table.rows[:2000]
    values = [row[name] for row in sample if row.get(name) is not None]
    stats = {"size": len(sample), "missing": len(sample) - len(values), "unique": len(set(values))}
    if values and dtype in {"DATE", "TIMESTAMP"}:
        stats["range"] = [str(min(values)), str(max(values))]
    return stats


def _parsed_tables_to_specs(
    parsed_tables: List[ParsedTable],
    manifest: List[Dict[str, str]],
) -> List[SchemaTableSpec]:
    specs: List[SchemaTableSpec] = []
    for parsed, item in zip(parsed_tables, manifest):
        specs.append(
            SchemaTableSpec(
                logical_name=parsed.logical_name,
                physical_schema=item["physical_schema"],
                physical_name=item["physical_name"],
                display_name=parsed.display_name,
                object_type=parsed.object_type,
                row_estimate=parsed.row_count,
                comment=f"跳过全空行 {parsed.skipped_empty_rows} 行",
                fields=[
                    SchemaFieldSpec(
                        physical_name=col.physical_name,
                        display_name=col.display_name,
                        data_type=col.data_type,
                        nullable=col.nullable,
                        sensitive_risk_reason=col.sensitive_risk_reason,
                        profile=_column_profile(parsed, col.physical_name, col.data_type)
                        if not col.sensitive_risk_reason else None,
                    )
                    for col in parsed.columns
                ],
            )
        )
    return specs


def _build_file_import_summary(parsed: ParsedFileResult) -> Dict[str, Any]:
    return {
        "source_type": parsed.source_type,
        "detected_encoding": parsed.detected_encoding,
        "table_count": len(parsed.tables),
        "total_rows": parsed.total_rows,
        "skipped_empty_rows": parsed.skipped_empty_rows,
        "error_rows": 0,
    }


def _materialize_new_file_dataset(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: uuid.UUID,
    name: str,
    description: str,
    timezone_name: str,
    raw_object_key: str,
    parsed: ParsedFileResult,
) -> tuple[Dataset, DatasetVersion, Dict[str, Any], List[Dict[str, str]]]:
    engine = db.get_bind()
    manifest = materialize_version_tables(engine, dataset_id, 1, parsed.tables)
    now = datetime.now(timezone.utc)
    import_summary = _build_file_import_summary(parsed)

    dataset = Dataset(
        id=dataset_id,
        owner_id=owner_id,
        name=name.strip(),
        description=description.strip()
        or f"严格导入 {parsed.source_type}（{len(parsed.tables)} 张表，跳过全空行 {parsed.skipped_empty_rows} 行）",
        source_type=parsed.source_type,
        schema_revision=1,
        semantic_revision=1,
        timezone=timezone_name,
        status="AVAILABLE",
        import_summary_json=import_summary,
    )
    db.add(dataset)
    db.flush()

    physical_schema = manifest[0]["physical_schema"] if manifest else "imported"
    version = DatasetVersion(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        revision=1,
        physical_schema=physical_schema,
        status="ACTIVE",
        source_object_key=raw_object_key,
        tables_manifest_json=manifest,
        skipped_empty_rows=parsed.skipped_empty_rows,
        row_count=parsed.total_rows,
        committed_at=now,
    )
    db.add(version)
    db.flush()

    dataset.active_version_id = version.id
    specs = _parsed_tables_to_specs(parsed.tables, manifest)
    apply_schema_sync_and_invalidate(
        db,
        dataset,
        specs,
        version_id=version.id,
        active_revision=1,
    )
    return dataset, version, import_summary, manifest


def _apply_cow_replace_dataset(
    db: Session,
    *,
    dataset: Dataset,
    raw_object_key: str,
    parsed: ParsedFileResult,
) -> tuple[DatasetVersion, int, Dict[str, Any], List[Dict[str, str]]]:
    max_rev = int(
        db.scalar(
            select(func.max(DatasetVersion.revision)).where(DatasetVersion.dataset_id == dataset.id)
        )
        or 0
    )
    next_rev = max_rev + 1
    engine = db.get_bind()
    manifest = materialize_version_tables(engine, dataset.id, next_rev, parsed.tables)
    now = datetime.now(timezone.utc)

    if dataset.active_version_id is not None:
        prev_ver = db.scalar(
            select(DatasetVersion).where(DatasetVersion.id == dataset.active_version_id)
        )
        if prev_ver is not None and prev_ver.status == "ACTIVE":
            prev_ver.status = "RETIRED"
            prev_ver.retired_at = now

    physical_schema = manifest[0]["physical_schema"] if manifest else "imported"
    new_version = DatasetVersion(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        revision=next_rev,
        physical_schema=physical_schema,
        status="ACTIVE",
        source_object_key=raw_object_key,
        tables_manifest_json=manifest,
        skipped_empty_rows=parsed.skipped_empty_rows,
        row_count=parsed.total_rows,
        committed_at=now,
    )
    db.add(new_version)
    db.flush()

    import_summary = _build_file_import_summary(parsed)
    dataset.active_version_id = new_version.id
    dataset.import_summary_json = import_summary
    dataset.updated_at = now

    specs = _parsed_tables_to_specs(parsed.tables, manifest)
    schema_diff = apply_schema_sync_and_invalidate(
        db,
        dataset,
        specs,
        version_id=new_version.id,
        active_revision=next_rev,
    )
    if (
        schema_diff["invalidated_metrics"]
        or schema_diff["invalidated_relations"]
        or schema_diff["invalidated_terms"]
        or schema_diff["invalidated_examples"]
    ):
        dataset.status = "NEEDS_REPAIR"
    else:
        dataset.status = "AVAILABLE"

    return new_version, next_rev, schema_diff, manifest


def import_file_dataset(
    db: Session,
    *,
    owner_id: uuid.UUID,
    name: str,
    description: str,
    timezone_name: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str,
    csv_encoding: Optional[str],
    selected_sheets_raw: Optional[str],
    column_types_raw: Optional[str],
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Strictly parse Excel/CSV, store raw file in private MinIO, materialize V1 physical tables."""
    cfg = settings or get_settings()
    parsed = parse_file_strict(
        filename=filename,
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets=_parse_json_list_param(selected_sheets_raw),
        column_types=_parse_json_dict_param(column_types_raw),
        settings=cfg,
    )

    dataset_id = uuid.uuid4()
    raw_object_key = build_owner_object_key(owner_id, "uploads", uuid.uuid4(), filename)
    storage.put_object(
        object_key=raw_object_key,
        data=raw_bytes,
        content_type=content_type or "application/octet-stream",
        metadata={"owner_id": str(owner_id), "dataset_id": str(dataset_id)},
    )

    manifest: List[Dict[str, str]] = []
    engine = db.get_bind()
    try:
        dataset, version, import_summary, manifest = _materialize_new_file_dataset(
            db,
            owner_id=owner_id,
            dataset_id=dataset_id,
            name=name,
            description=description,
            timezone_name=timezone_name,
            raw_object_key=raw_object_key,
            parsed=parsed,
        )

        task, _ = create_background_task(
            db,
            event_bus,
            owner_id=owner_id,
            dataset_id=dataset.id,
            task_type="IMPORT_DATASET",
            payload_json={"filename": filename, "revision": 1},
            stage_message="严格校验与导入完成",
        )
        update_task_progress(
            db,
            event_bus,
            task.id,
            status_value="SUCCEEDED",
            progress=100,
            stage_message="严格导入完成",
            result_json={"dataset_id": str(dataset.id), "version_id": str(version.id), **import_summary},
        )
        db.refresh(dataset)
        detail = serialize_dataset_detail(db, dataset)
        detail["task_id"] = str(task.id)
        return detail
    except Exception:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        try:
            storage.delete_object(raw_object_key)
        except StorageObjectNotFoundError:
            pass
        raise


def enqueue_async_file_import(
    db: Session,
    *,
    owner_id: uuid.UUID,
    name: str,
    description: str,
    timezone_name: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str,
    csv_encoding: Optional[str],
    selected_sheets_raw: Optional[str],
    column_types_raw: Optional[str],
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Upload raw file to private MinIO and enqueue async Celery dataset import task (P7-07)."""
    cfg = settings or get_settings()
    check_file_extension_and_size(filename, raw_bytes, cfg)
    raw_object_key = build_owner_object_key(owner_id, "uploads", uuid.uuid4(), filename)
    storage.put_object(
        object_key=raw_object_key,
        data=raw_bytes,
        content_type=content_type or "application/octet-stream",
        metadata={"owner_id": str(owner_id), "mode": "async_import"},
    )
    try:
        task, _ = create_background_task(
            db,
            event_bus,
            owner_id=owner_id,
            task_type="IMPORT_DATASET",
            payload_json={
                "owner_id": str(owner_id),
                "raw_object_key": raw_object_key,
                "filename": filename,
                "content_type": content_type or "application/octet-stream",
                "name": name.strip(),
                "description": description.strip(),
                "timezone": timezone_name,
                "csv_encoding": csv_encoding,
                "selected_sheets_raw": selected_sheets_raw,
                "column_types_raw": column_types_raw,
            },
            stage_message="已接收文件，等待后台导入执行",
        )
    except Exception:
        try:
            storage.delete_object(raw_object_key)
        except StorageObjectNotFoundError:
            pass
        raise
    return {
        "task_id": str(task.id),
        "status": task.status,
        "task_type": task.task_type,
        "async_mode": True,
    }


def execute_async_file_import(
    db: Session,
    *,
    task_id: str,
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Execute queued Excel/CSV import in Celery worker with strict validation and cleanup."""
    cfg = settings or get_settings()
    parsed_task_id = parse_uuid(task_id, ErrorCode.NOT_FOUND, "后台任务不存在。")
    task = db.scalar(select(BackgroundTask).where(BackgroundTask.id == parsed_task_id))
    if task is None:
        return {"task_id": task_id, "status": "SKELETON"}
    if task.status == "CANCELLED":
        return {"task_id": task_id, "status": "CANCELLED"}

    payload = dict(task.payload_json or {})
    raw_object_key = str(payload.get("raw_object_key") or "")
    filename = str(payload.get("filename") or "")
    owner_id = uuid.UUID(str(payload.get("owner_id") or task.owner_id))

    manifest: List[Dict[str, str]] = []
    engine = db.get_bind()
    try:
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="RUNNING",
            progress=15,
            stage_message="正在从私有存储读取文件",
        )
        raw_bytes, _ctype = storage.get_object(raw_object_key)

        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="RUNNING",
            progress=40,
            stage_message="正在执行严格格式与类型校验",
        )
        parsed = parse_file_strict(
            filename=filename,
            raw_bytes=raw_bytes,
            csv_encoding=payload.get("csv_encoding"),
            selected_sheets=_parse_json_list_param(payload.get("selected_sheets_raw")),
            column_types=_parse_json_dict_param(payload.get("column_types_raw")),
            settings=cfg,
        )

        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="RUNNING",
            progress=75,
            stage_message="正在写入版本化物理表与元数据",
        )
        dataset_id = uuid.uuid4()
        dataset, version, import_summary, manifest = _materialize_new_file_dataset(
            db,
            owner_id=owner_id,
            dataset_id=dataset_id,
            name=str(payload.get("name") or filename),
            description=str(payload.get("description") or ""),
            timezone_name=str(payload.get("timezone") or "Asia/Shanghai"),
            raw_object_key=raw_object_key,
            parsed=parsed,
        )
        task_row = db.scalar(select(BackgroundTask).where(BackgroundTask.id == parsed_task_id))
        if task_row is not None:
            task_row.dataset_id = dataset.id
            db.commit()

        result_payload = {
            "dataset_id": str(dataset.id),
            "version_id": str(version.id),
            **import_summary,
        }
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="SUCCEEDED",
            progress=100,
            stage_message="严格导入完成",
            result_json=result_payload,
        )
        return {"task_id": task_id, "status": "SUCCEEDED", **result_payload}
    except AppError as exc:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        if raw_object_key:
            try:
                storage.delete_object(raw_object_key)
            except StorageObjectNotFoundError:
                pass
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="FAILED",
            progress=100,
            stage_message="后台导入校验失败",
            error_code=exc.code,
            error_message=exc.message,
        )
        return {"task_id": task_id, "status": "FAILED", "error_code": exc.code}
    except Exception as exc:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        if raw_object_key:
            try:
                storage.delete_object(raw_object_key)
            except StorageObjectNotFoundError:
                pass
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="FAILED",
            progress=100,
            stage_message="后台导入执行失败",
            error_code=ErrorCode.TASK_FAILED,
            error_message=f"后台导入失败（{type(exc).__name__}）",
        )
        raise


def replace_file_dataset(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str,
    csv_encoding: Optional[str],
    selected_sheets_raw: Optional[str],
    column_types_raw: Optional[str],
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Copy-on-Write atomic replacement of an Excel/CSV dataset (D-02 / P-08 / AC-08 / AC-56)."""
    cfg = settings or get_settings()
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    if dataset.source_type not in {"EXCEL", "CSV"}:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="仅 Excel / CSV 数据集支持文件原子替换。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    parsed = parse_file_strict(
        filename=filename,
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets=_parse_json_list_param(selected_sheets_raw),
        column_types=_parse_json_dict_param(column_types_raw),
        settings=cfg,
    )

    raw_object_key = build_owner_object_key(owner_id, "uploads", uuid.uuid4(), filename)
    storage.put_object(
        object_key=raw_object_key,
        data=raw_bytes,
        content_type=content_type or "application/octet-stream",
        metadata={"owner_id": str(owner_id), "dataset_id": str(dataset.id)},
    )

    engine = db.get_bind()
    manifest: List[Dict[str, str]] = []
    try:
        new_version, next_rev, schema_diff, manifest = _apply_cow_replace_dataset(
            db,
            dataset=dataset,
            raw_object_key=raw_object_key,
            parsed=parsed,
        )

        task, _ = create_background_task(
            db,
            event_bus,
            owner_id=owner_id,
            dataset_id=dataset.id,
            task_type="REPLACE_DATASET",
            payload_json={"filename": filename, "revision": next_rev},
            stage_message="正在原子切换数据集版本指针",
        )
        update_task_progress(
            db,
            event_bus,
            task.id,
            status_value="SUCCEEDED",
            progress=100,
            stage_message=f"数据集已原子切换至 v{next_rev}",
            result_json={
                "dataset_id": str(dataset.id),
                "version_id": str(new_version.id),
                "revision": next_rev,
                "schema_diff": schema_diff,
            },
        )
        db.refresh(dataset)

        reclaimed_ids = reclaim_retired_versions(db, engine, dataset_id=dataset.id)

        detail = serialize_dataset_detail(db, dataset)
        detail["task_id"] = str(task.id)
        detail["schema_diff"] = schema_diff
        detail["reclaimed_version_ids"] = [str(vid) for vid in reclaimed_ids]
        return detail
    except Exception:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        try:
            storage.delete_object(raw_object_key)
        except StorageObjectNotFoundError:
            pass
        raise


def enqueue_async_file_replace(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str,
    csv_encoding: Optional[str],
    selected_sheets_raw: Optional[str],
    column_types_raw: Optional[str],
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Upload replacement file to MinIO and enqueue async CoW replace task (P7-07)."""
    cfg = settings or get_settings()
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    if dataset.source_type not in {"EXCEL", "CSV"}:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="仅 Excel / CSV 数据集支持文件原子替换。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    check_file_extension_and_size(filename, raw_bytes, cfg)
    raw_object_key = build_owner_object_key(owner_id, "uploads", uuid.uuid4(), filename)
    storage.put_object(
        object_key=raw_object_key,
        data=raw_bytes,
        content_type=content_type or "application/octet-stream",
        metadata={"owner_id": str(owner_id), "dataset_id": str(dataset.id), "mode": "async_replace"},
    )
    try:
        task, _ = create_background_task(
            db,
            event_bus,
            owner_id=owner_id,
            dataset_id=dataset.id,
            task_type="REPLACE_DATASET",
            payload_json={
                "owner_id": str(owner_id),
                "dataset_id": str(dataset.id),
                "raw_object_key": raw_object_key,
                "filename": filename,
                "content_type": content_type or "application/octet-stream",
                "csv_encoding": csv_encoding,
                "selected_sheets_raw": selected_sheets_raw,
                "column_types_raw": column_types_raw,
            },
            stage_message="已接收新版本文件，等待后台原子替换",
        )
    except Exception:
        try:
            storage.delete_object(raw_object_key)
        except StorageObjectNotFoundError:
            pass
        raise
    return {
        "task_id": str(task.id),
        "dataset_id": str(dataset.id),
        "status": task.status,
        "task_type": task.task_type,
        "async_mode": True,
    }


def execute_async_file_replace(
    db: Session,
    *,
    task_id: str,
    storage: ObjectStorage,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Execute queued Copy-on-Write dataset replacement in Celery worker, preserving V1 on failure."""
    cfg = settings or get_settings()
    parsed_task_id = parse_uuid(task_id, ErrorCode.NOT_FOUND, "后台任务不存在。")
    task = db.scalar(select(BackgroundTask).where(BackgroundTask.id == parsed_task_id))
    if task is None:
        return {"task_id": task_id, "status": "SKELETON"}
    if task.status == "CANCELLED":
        return {"task_id": task_id, "status": "CANCELLED"}

    payload = dict(task.payload_json or {})
    raw_object_key = str(payload.get("raw_object_key") or "")
    filename = str(payload.get("filename") or "")
    owner_id = uuid.UUID(str(payload.get("owner_id") or task.owner_id))
    dataset_id = str(payload.get("dataset_id") or task.dataset_id or "")

    manifest: List[Dict[str, str]] = []
    engine = db.get_bind()
    try:
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="RUNNING",
            progress=20,
            stage_message="正在读取新版本文件并校验结构",
        )
        dataset = get_owned_dataset(db, owner_id, dataset_id)
        raw_bytes, _ctype = storage.get_object(raw_object_key)
        parsed = parse_file_strict(
            filename=filename,
            raw_bytes=raw_bytes,
            csv_encoding=payload.get("csv_encoding"),
            selected_sheets=_parse_json_list_param(payload.get("selected_sheets_raw")),
            column_types=_parse_json_dict_param(payload.get("column_types_raw")),
            settings=cfg,
        )

        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="RUNNING",
            progress=70,
            stage_message="正在构建新版本物理表并切换指针",
        )
        new_version, next_rev, schema_diff, manifest = _apply_cow_replace_dataset(
            db,
            dataset=dataset,
            raw_object_key=raw_object_key,
            parsed=parsed,
        )
        db.commit()
        reclaimed_ids = reclaim_retired_versions(db, engine, dataset_id=dataset.id)
        result_payload = {
            "dataset_id": str(dataset.id),
            "version_id": str(new_version.id),
            "revision": next_rev,
            "schema_diff": schema_diff,
            "reclaimed_version_ids": [str(vid) for vid in reclaimed_ids],
        }
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="SUCCEEDED",
            progress=100,
            stage_message=f"数据集已原子切换至 v{next_rev}",
            result_json=result_payload,
        )
        return {"task_id": task_id, "status": "SUCCEEDED", **result_payload}
    except AppError as exc:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        if raw_object_key:
            try:
                storage.delete_object(raw_object_key)
            except StorageObjectNotFoundError:
                pass
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="FAILED",
            progress=100,
            stage_message="新版本校验失败，已保留原版本",
            error_code=exc.code,
            error_message=exc.message,
        )
        return {"task_id": task_id, "status": "FAILED", "error_code": exc.code}
    except Exception as exc:
        db.rollback()
        if manifest:
            drop_physical_tables(engine, manifest_entries=manifest)
        if raw_object_key:
            try:
                storage.delete_object(raw_object_key)
            except StorageObjectNotFoundError:
                pass
        update_task_progress(
            db,
            event_bus,
            parsed_task_id,
            status_value="FAILED",
            progress=100,
            stage_message="后台替换执行失败，已保留原版本",
            error_code=ErrorCode.TASK_FAILED,
            error_message=f"后台替换失败（{type(exc).__name__}）",
        )
        raise


def _introspected_to_specs(tables: List[IntrospectedTable]) -> List[SchemaTableSpec]:
    return [
        SchemaTableSpec(
            logical_name=t.physical_name,
            physical_schema=t.schema_name,
            physical_name=t.physical_name,
            display_name=t.physical_name,
            object_type=t.object_type,
            row_estimate=t.row_estimate,
            comment=t.comment,
            fields=[
                SchemaFieldSpec(
                    physical_name=c.physical_name,
                    display_name=c.physical_name,
                    data_type=c.data_type,
                    nullable=c.nullable,
                    comment=c.comment,
                    sensitive_risk_reason=detect_sensitive_reason(c.physical_name),
                )
                for c in t.columns
            ],
        )
        for t in tables
    ]


def create_mysql_dataset(
    db: Session,
    *,
    owner_id: uuid.UUID,
    payload: DatasetCreateRequest,
    inspector: MySQLInspector,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    if payload.kind != SourceKind.MYSQL:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Excel/CSV 数据集请通过 /datasets/import 接口上传创建。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if not payload.datasource_id:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="创建 MySQL 数据集必须指定 datasource_id。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if not payload.selected_tables:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="请至少选择一张授权表或视图（AC-04）。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    ds = get_owned_datasource(db, owner_id, payload.datasource_id)
    password = decrypt_secret(ds.config_ciphertext, settings or get_settings())
    selected_unique = list(dict.fromkeys(payload.selected_tables))

    introspected = inspector.introspect_schema(
        host=ds.host,
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        selected_tables=selected_unique,
    )
    found_names = {t.physical_name for t in introspected}
    missing = sorted(set(selected_unique) - found_names)
    if missing:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"所选表或视图在源库中不存在: {', '.join(missing)}",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details={"missing_tables": missing},
        )

    dataset = Dataset(
        id=uuid.uuid4(),
        owner_id=owner_id,
        datasource_id=ds.id,
        name=payload.name.strip(),
        description=payload.description.strip()
        or f"MySQL 只读直连，已授权 {len(introspected)} 个表/视图",
        source_type="MYSQL",
        schema_revision=1,
        semantic_revision=1,
        timezone=payload.timezone,
        status="AVAILABLE",
    )
    db.add(dataset)
    db.flush()

    apply_schema_sync_and_invalidate(
        db,
        dataset,
        _introspected_to_specs(introspected),
        version_id=None,
        active_revision=1,
    )
    db.flush()

    _draft_mysql_relations(db, dataset, introspected, found_names)
    db.commit()
    db.refresh(dataset)
    return serialize_dataset_detail(db, dataset)


def _draft_mysql_relations(db: Session, dataset: Dataset, introspected, added: set[str]) -> None:
    # Auto-create DRAFT PK_FK candidate relations only between authorized selected tables
    tables_by_name = {
        tbl.logical_name: tbl
        for tbl in db.scalars(
            select(DatasetTable).where(
                DatasetTable.dataset_id == dataset.id,
                DatasetTable.is_active.is_(True),
            )
        ).all()
    }
    fields_by_table_col: Dict[tuple[uuid.UUID, str], DatasetField] = {}
    for tbl in tables_by_name.values():
        for fld in db.scalars(
            select(DatasetField).where(DatasetField.table_id == tbl.id, DatasetField.is_active.is_(True))
        ).all():
            fields_by_table_col[(tbl.id, fld.physical_name)] = fld

    for t in introspected:
        left_tbl = tables_by_name.get(t.physical_name)
        if left_tbl is None:
            continue
        for keys in foreign_key_groups(t):
            if t.physical_name not in added and keys[0].right_table not in added:
                continue
            right_tbl = tables_by_name.get(keys[0].right_table)
            if right_tbl is None:
                continue
            join_keys = []
            for fk in keys:
                left_fld = fields_by_table_col.get((left_tbl.id, fk.left_column))
                right_fld = fields_by_table_col.get((right_tbl.id, fk.right_column))
                if left_fld is None or right_fld is None:
                    break
                join_keys.append({
                    "left_field_id": str(left_fld.id),
                    "right_field_id": str(right_fld.id),
                })
            if len(join_keys) != len(keys):
                continue
            db.add(
                TableRelation(
                    id=uuid.uuid4(),
                    dataset_id=dataset.id,
                    left_table_id=left_tbl.id,
                    right_table_id=right_tbl.id,
                    join_keys=join_keys,
                    cardinality="N:1",
                    source="PK_FK",
                    status="DRAFT",
                )
            )


def add_mysql_tables(db: Session, *, owner_id: uuid.UUID, dataset_id: str,
                     selected_tables: list[str], inspector: MySQLInspector, settings: Settings):
    dataset = get_owned_dataset(db, owner_id, dataset_id, lock=True)
    if dataset.source_type != "MYSQL" or not dataset.datasource_id or dataset.status != "AVAILABLE":
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="仅可向正常使用中的 MySQL 数据集补充表。")
    ds = get_owned_datasource(db, owner_id, str(dataset.datasource_id))
    existing = set(db.scalars(select(DatasetTable.physical_name).where(
        DatasetTable.dataset_id == dataset.id, DatasetTable.is_active.is_(True)
    )))
    added = set(selected_tables) - existing
    if not added:
        return serialize_dataset_detail(db, dataset)
    names = existing | added
    if len({n.casefold() for n in names}) != len(names):
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="表名仅大小写不同，请核对后再补充。")
    tables = inspector.introspect_schema(
        host=ds.host, port=ds.port, database=ds.database_name, username=ds.username,
        password=decrypt_secret(ds.config_ciphertext, settings), selected_tables=sorted(names),
    )
    if {t.physical_name for t in tables} != names or any(
        t.schema_name != ds.database_name or not t.columns for t in tables
    ):
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422,
                       message="部分表已不可用，请刷新表列表后重试。原数据集未变更。")
    apply_schema_sync_and_invalidate(
        db, dataset, _introspected_to_specs([t for t in tables if t.physical_name in added]),
        active_revision=dataset.schema_revision + 1, append_only=True,
    )
    if dataset.description == f"MySQL 只读直连，已授权 {len(existing)} 个表/视图":
        dataset.description = f"MySQL 只读直连，已授权 {len(names)} 个表/视图"
    db.flush()
    _draft_mysql_relations(db, dataset, tables, added)
    db.commit()
    db.refresh(dataset)
    return serialize_dataset_detail(db, dataset)


def refresh_mysql_dataset_schema(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    inspector: MySQLInspector,
    event_bus: TaskEventBus,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id, lock=True)
    if dataset.source_type != "MYSQL" or dataset.datasource_id is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="仅 MySQL 数据集支持只读 Schema 刷新。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    ds = get_owned_datasource(db, owner_id, str(dataset.datasource_id))

    authorized_tables = [
        tbl.logical_name
        for tbl in db.scalars(
            select(DatasetTable).where(
                DatasetTable.dataset_id == dataset.id,
                DatasetTable.is_active.is_(True),
            )
        ).all()
    ]

    password = decrypt_secret(ds.config_ciphertext, settings or get_settings())
    introspected = inspector.introspect_schema(
        host=ds.host,
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=password,
        selected_tables=authorized_tables,
    )

    schema_diff = apply_schema_sync_and_invalidate(
        db,
        dataset,
        _introspected_to_specs(introspected),
        version_id=None,
        active_revision=dataset.schema_revision,
    )
    if (
        schema_diff["invalidated_metrics"]
        or schema_diff["invalidated_relations"]
        or schema_diff["invalidated_terms"]
        or schema_diff["invalidated_examples"]
    ):
        dataset.status = "NEEDS_REPAIR"
    else:
        dataset.status = "AVAILABLE"
    ds.last_checked_at = datetime.now(timezone.utc)

    task, _ = create_background_task(
        db,
        event_bus,
        owner_id=owner_id,
        dataset_id=dataset.id,
        task_type="REFRESH_SCHEMA",
        stage_message="MySQL 只读 Schema 差异比对完成",
    )
    update_task_progress(
        db,
        event_bus,
        task.id,
        status_value="SUCCEEDED",
        progress=100,
        stage_message="Schema 刷新完成",
        result_json={"dataset_id": str(dataset.id), "schema_diff": schema_diff},
    )
    db.refresh(dataset)

    detail = serialize_dataset_detail(db, dataset)
    detail["task_id"] = str(task.id)
    detail["schema_diff"] = schema_diff
    return detail


def delete_dataset(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    storage: ObjectStorage,
) -> Dict[str, Any]:
    """Delete dataset & physical tables/objects without deleting shared MySQL datasource (P-09)."""
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    now = datetime.now(timezone.utc)
    engine = db.get_bind()

    versions = db.scalars(
        select(DatasetVersion).where(DatasetVersion.dataset_id == dataset.id)
    ).all()
    for ver in versions:
        if ver.tables_manifest_json:
            drop_physical_tables(engine, manifest_entries=ver.tables_manifest_json)
        if ver.source_object_key:
            try:
                storage.delete_object(ver.source_object_key)
            except StorageObjectNotFoundError:
                pass
        if ver.status != "CLEANED":
            ver.status = "CLEANED"
            ver.retired_at = ver.retired_at or now

    tables = db.scalars(select(DatasetTable).where(DatasetTable.dataset_id == dataset.id)).all()
    for tbl in tables:
        tbl.is_active = False
        fields = db.scalars(select(DatasetField).where(DatasetField.table_id == tbl.id)).all()
        for fld in fields:
            fld.is_active = False

    # Disable semantic assets synchronously to stop Few-shot retrieval & planning (P5-04 / AC-32)
    from app.modules.analysis.models import SavedAnalysis
    from app.modules.query.models import ExportJob, QueryExecution, QueryResult, QuerySession
    from app.modules.query.retrieval.hybrid_search import delete_dataset_embeddings
    from app.modules.semantics.models import (
        MetricDefinition,
        SemanticRule,
        SemanticTerm,
        SqlExample,
        TableRelation,
    )

    for model_cls in (SqlExample, MetricDefinition, SemanticRule, SemanticTerm, TableRelation):
        rows = db.scalars(select(model_cls).where(model_cls.dataset_id == dataset.id)).all()
        for item in rows:
            item.status = "DISABLED"
    delete_dataset_embeddings(db, dataset_id=dataset.id)

    # Scrub cached result rows, MinIO exports/results, and execution SQL/bind params
    ds_results = db.scalars(select(QueryResult).where(QueryResult.dataset_id == dataset.id)).all()
    for r in ds_results:
        if r.result_location:
            try:
                storage.delete_object(r.result_location)
            except StorageObjectNotFoundError:
                pass
        r.result_location = None
        r.preview_rows_json = []

    ds_exports = db.scalars(select(ExportJob).where(ExportJob.dataset_id == dataset.id)).all()
    for ej in ds_exports:
        if ej.file_object_key:
            try:
                storage.delete_object(ej.file_object_key)
            except StorageObjectNotFoundError:
                pass
        ej.file_object_key = None
        ej.status = "DELETED"

    ds_sessions = db.scalars(
        select(QuerySession).where(
            QuerySession.dataset_id == dataset.id,
            QuerySession.deleted_at.is_(None),
        )
    ).all()
    ds_session_ids = [s.id for s in ds_sessions]
    for s in ds_sessions:
        s.deleted_at = now

    if ds_session_ids:
        from app.modules.query.models import QueryAttempt

        ds_execs = db.scalars(
            select(QueryExecution)
            .join(QueryAttempt, QueryExecution.attempt_id == QueryAttempt.id)
            .where(QueryAttempt.session_id.in_(ds_session_ids))
        ).all()
        for ex in ds_execs:
            ex.bind_params_ciphertext = None
            ex.sql_redacted = "[CLEARED_ON_DATASET_DELETE]"

    # Keep non-sensitive SavedAnalysis definitions, clear snapshots, mark DATASET_DELETED (AC-32)
    ds_analyses = db.scalars(
        select(SavedAnalysis).where(
            SavedAnalysis.dataset_id == dataset.id,
            SavedAnalysis.status != "DELETED",
        )
    ).all()
    for an in ds_analyses:
        an.latest_result_id = None
        an.latest_snapshot_json = None
        an.status = "DATASET_DELETED"

    # Clear datasource reference without deleting Datasource (P-09 / AC-57)
    preserved_datasource_id = str(dataset.datasource_id) if dataset.datasource_id else None
    dataset.datasource_id = None
    dataset.active_version_id = None
    dataset.status = "DELETED"
    dataset.deleted_at = now
    db.commit()

    return {
        "deleted": True,
        "dataset_id": str(dataset.id),
        "preserved_datasource_id": preserved_datasource_id,
    }

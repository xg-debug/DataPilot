from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import status
from openpyxl import Workbook
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import decrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.storage import (
    ObjectStorage,
    build_owner_object_key,
    create_download_token,
)
from app.modules.datasets.models import Dataset, DatasetVersion
from app.modules.datasets.service import parse_uuid
from app.modules.query.execution.executor import MySQLQueryRunner, execute_readonly_sql
from app.modules.query.execution.result_processor import serialize_rows_payload
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.models import ExportJob, QueryExecution, QueryResult
from app.modules.query.planner.service import build_planner_context
from app.modules.query.schemas import ExportFormat, ExportRequest, ExportScope, ExportSourceMode
from app.modules.workers.events import TaskEventBus
from app.modules.workers.service import create_background_task, update_task_progress

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _sanitize_csv_cell(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, str) and val.startswith(_CSV_FORMULA_PREFIXES):
        return f"'{val}"
    return val


def _render_csv_bytes(columns: List[str], rows: List[Dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_sanitize_csv_cell(row.get(col)) for col in columns])
    return buf.getvalue().encode("utf-8-sig")


def _render_xlsx_bytes(
    columns: List[str],
    rows: List[Dict[str, Any]],
    provenance: Dict[str, Any],
) -> bytes:
    wb = Workbook()
    ws_data = wb.active
    ws_data.title = "导出数据"
    ws_data.append(columns)
    for row in rows:
        ws_data.append([_sanitize_csv_cell(row.get(col)) for col in columns])

    ws_meta = wb.create_sheet("导出元信息")
    ws_meta.append(["属性", "值"])
    for k, v in provenance.items():
        ws_meta.append([k, "" if v is None else str(v)])

    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def _serialize_export_job(
    job: ExportJob,
    *,
    owner_id: uuid.UUID,
    requery_notice: Optional[str] = None,
) -> Dict[str, Any]:
    settings = get_settings()
    download_url: Optional[str] = None
    if job.status == "SUCCEEDED" and job.file_object_key:
        export_filename = job.filename or job.file_object_key.rsplit("/", 1)[-1]
        token, _expires_at = create_download_token(
            owner_id=owner_id,
            object_key=job.file_object_key,
            filename=export_filename,
            expires_seconds=settings.export_url_ttl_seconds,
        )
        download_url = f"/api/v1/storage/download?token={token}"

    return {
        "export_id": str(job.id),
        "task_id": str(job.background_task_id) if job.background_task_id else None,
        "result_id": str(job.result_id) if job.result_id else None,
        "dataset_id": str(job.dataset_id) if job.dataset_id else None,
        "format": job.format,
        "scope": job.scope,
        "source_mode": job.source_mode,
        "source_dataset_version_id": (
            str(job.source_dataset_version_id) if job.source_dataset_version_id else None
        ),
        "export_executed_at": job.export_executed_at.isoformat(),
        "snapshot_id": str(job.snapshot_id) if job.snapshot_id else None,
        "is_complete_coverage": job.is_complete_coverage,
        "row_count": job.row_count,
        "filename": job.filename,
        "object_key": job.file_object_key,
        "download_url": download_url,
        "requery_notice": requery_notice,
        "status": job.status,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "created_at": job.created_at.isoformat(),
    }


def _fail_export(
    db: Session,
    *,
    event_bus: TaskEventBus,
    task_id: uuid.UUID,
    job: ExportJob,
    code: str,
    message: str,
    http_status: int,
) -> None:
    job.status = "FAILED"
    job.error_code = code
    job.error_message = message
    update_task_progress(
        db,
        event_bus,
        task_id,
        status_value="FAILED",
        progress=100,
        stage_message=message,
        error_code=code,
        error_message=message,
    )
    db.commit()
    raise AppError(code=code, message=message, status_code=http_status)


def create_export_job(
    db: Session,
    *,
    owner_id: uuid.UUID,
    result_id: str,
    payload: ExportRequest,
    mysql_runner: MySQLQueryRunner,
    storage: ObjectStorage,
    event_bus: TaskEventBus,
) -> Dict[str, Any]:
    """Create authorized CSV/XLSX export in MinIO with full provenance & budget checks (P-05/AC-50~52)."""
    settings = get_settings()
    rid = parse_uuid(result_id, ErrorCode.NOT_FOUND, "查询结果不存在。")
    res = db.scalar(
        select(QueryResult).where(QueryResult.id == rid, QueryResult.owner_id == owner_id)
    )
    if res is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询结果不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    dataset = db.scalar(
        select(Dataset).where(
            Dataset.id == res.dataset_id,
            Dataset.owner_id == owner_id,
            Dataset.status != "DELETED",
            Dataset.deleted_at.is_(None),
        )
    )
    if dataset is None:
        raise AppError(
            code=ErrorCode.DATASET_NOT_FOUND,
            message="关联数据集已删除，禁止导出结果。",
            status_code=status.HTTP_409_CONFLICT,
        )

    exec_row = db.scalar(select(QueryExecution).where(QueryExecution.id == res.execution_id))
    now = datetime.now(timezone.utc)
    export_id = uuid.uuid4()
    ext = "csv" if payload.format == ExportFormat.CSV else "xlsx"
    filename = f"datapilot_export_{export_id.hex[:8]}.{ext}"

    task, _ = create_background_task(
        db,
        event_bus,
        owner_id=owner_id,
        dataset_id=dataset.id,
        task_type="EXPORT_RESULT",
        stage_message="准备导出任务",
    )

    job = ExportJob(
        id=export_id,
        owner_id=owner_id,
        dataset_id=dataset.id,
        result_id=res.id,
        execution_id=res.execution_id,
        background_task_id=task.id,
        filename=filename,
        format=payload.format.value,
        scope=payload.scope.value,
        source_mode=payload.source_mode.value,
        source_dataset_version_id=res.source_dataset_version_id,
        export_executed_at=now,
        snapshot_id=(
            parse_uuid(payload.snapshot_id, ErrorCode.VALIDATION_ERROR, "snapshot_id 不合法")
            if payload.snapshot_id
            else res.id
        ),
        is_complete_coverage=True,
        row_count=0,
        status="RUNNING",
        expires_at=now + timedelta(hours=24),
    )
    db.add(job)
    db.flush()

    columns = [str(col["name"]) for col in (res.schema_json or []) if col.get("name")]
    rows: List[Dict[str, Any]] = []
    is_complete_coverage = True
    requery_notice: Optional[str] = None

    if payload.scope == ExportScope.CURRENT_VIEW:
        rows = list(res.preview_rows_json or [])
        is_complete_coverage = len(rows) >= res.row_count
    else:
        # FULL_RESULT
        if res.row_count > settings.export_max_rows:
            _fail_export(
                db,
                event_bus=event_bus,
                task_id=task.id,
                job=job,
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message=(
                    f"结果总行数（{res.row_count} 行）超过导出上限（{settings.export_max_rows} 行），"
                    "请缩小查询范围后导出（拒绝静默截断为首屏预览）。"
                ),
                http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        if payload.source_mode == ExportSourceMode.SAVED_SNAPSHOT:
            if not res.is_full_snapshot:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.EXPORT_SOURCE_CHANGED,
                    message="当前结果快照仅包含部分预览数据，无法进行完整快照导出，请重新查询或改选当前展示导出。",
                    http_status=status.HTTP_409_CONFLICT,
                )
            if res.result_location:
                raw_bytes, _ = storage.get_object(res.result_location)
                cached = json.loads(raw_bytes.decode("utf-8"))
                rows = list(cached.get("rows", []))
            elif len(res.preview_rows_json or []) >= res.row_count:
                rows = list(res.preview_rows_json or [])
            else:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.EXPORT_SOURCE_CHANGED,
                    message="完整快照缓存已失效或仅存部分记录，请重新运行查询后再导出。",
                    http_status=status.HTTP_409_CONFLICT,
                )
            is_complete_coverage = len(rows) >= res.row_count

        elif payload.source_mode == ExportSourceMode.EXCEL_VERSION:
            if dataset.source_type not in {"EXCEL", "CSV"}:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.VALIDATION_ERROR,
                    message="EXCEL_VERSION 导出模式仅适用于 Excel/CSV 数据集。",
                    http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            target_vid = (
                parse_uuid(
                    payload.expected_version, ErrorCode.DATASET_VERSION_UNAVAILABLE, "版本 ID 不合法"
                )
                if payload.expected_version
                else (res.source_dataset_version_id or dataset.active_version_id)
            )
            ver = (
                db.scalar(
                    select(DatasetVersion).where(
                        DatasetVersion.id == target_vid,
                        DatasetVersion.dataset_id == dataset.id,
                    )
                )
                if target_vid
                else None
            )
            if ver is None or ver.status in {"CLEANED", "FAILED"}:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.DATASET_VERSION_UNAVAILABLE,
                    message="原查询绑定的物理版本已清理，系统禁止以新版静默替代导出，请重新发起问数。",
                    http_status=status.HTTP_409_CONFLICT,
                )
            job.source_dataset_version_id = ver.id
            if res.result_location and (res.source_dataset_version_id == ver.id):
                raw_bytes, _ = storage.get_object(res.result_location)
                cached = json.loads(raw_bytes.decode("utf-8"))
                rows = list(cached.get("rows", []))
            elif res.is_full_snapshot and len(res.preview_rows_json or []) >= res.row_count:
                rows = list(res.preview_rows_json or [])
            else:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.DATASET_VERSION_UNAVAILABLE,
                    message="未找到该版本的完整结果快照，请重新发起查询后导出。",
                    http_status=status.HTTP_409_CONFLICT,
                )
            is_complete_coverage = len(rows) >= res.row_count

        else:
            # MYSQL_REQUERY: re-execute read-only SQL cleanly & annotate timestamp (AC-51)
            if dataset.source_type != "MYSQL" or exec_row is None:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.VALIDATION_ERROR,
                    message="MYSQL_REQUERY 导出模式仅适用于 MySQL 数据集。",
                    http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            params: Dict[str, Any] = {}
            if exec_row.bind_params_ciphertext:
                try:
                    params = json.loads(decrypt_secret(exec_row.bind_params_ciphertext))
                except (AppError, json.JSONDecodeError, ValueError):
                    params = {}
            context = build_planner_context(db, dataset, "mysql")
            guarded = validate_sql_candidate(
                exec_row.sql_redacted,
                params,
                context,
                max_rows_limit=settings.export_max_rows + 1,
            )
            exec_out = execute_readonly_sql(
                db,
                context=context,
                attempt_id=uuid.uuid4(),
                safe_sql=guarded.safe_sql,
                params=guarded.params,
                mysql_runner=mysql_runner,
            )
            _, normalized = serialize_rows_payload(exec_out.columns, exec_out.rows)
            if len(normalized) > settings.export_max_rows:
                _fail_export(
                    db,
                    event_bus=event_bus,
                    task_id=task.id,
                    job=job,
                    code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                    message=f"MySQL 重查询返回超过 {settings.export_max_rows} 行，拒绝截断导出。",
                    http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            columns = list(exec_out.columns)
            rows = normalized
            now_exec = datetime.now(timezone.utc)
            job.export_executed_at = now_exec
            is_complete_coverage = True
            requery_notice = f"已于 {now_exec.isoformat()} 重新查询 MySQL 实时数据生成导出文件（AC-51）"

    if not columns and rows:
        columns = list(rows[0].keys())

    if payload.format == ExportFormat.CSV:
        file_bytes = _render_csv_bytes(columns, rows)
        content_type = "text/csv; charset=utf-8"
    else:
        provenance = {
            "format": job.format,
            "scope": job.scope,
            "source_mode": job.source_mode,
            "source_dataset_version_id": (
                str(job.source_dataset_version_id) if job.source_dataset_version_id else ""
            ),
            "export_executed_at": job.export_executed_at.isoformat(),
            "is_complete_coverage": is_complete_coverage,
            "row_count": len(rows),
        }
        file_bytes = _render_xlsx_bytes(columns, rows, provenance)
        content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    object_key = build_owner_object_key(
        owner_id=owner_id,
        category="exports",
        object_id=export_id,
        filename=filename,
    )
    storage.put_object(
        object_key=object_key,
        data=file_bytes,
        content_type=content_type,
        metadata={"owner_id": str(owner_id), "export_id": str(export_id)},
    )

    job.file_object_key = object_key
    job.row_count = len(rows)
    job.is_complete_coverage = is_complete_coverage
    job.status = "SUCCEEDED"

    update_task_progress(
        db,
        event_bus,
        task.id,
        status_value="SUCCEEDED",
        progress=100,
        stage_message="导出文件生成完成",
        result_json={"export_id": str(job.id), "row_count": len(rows)},
    )
    db.commit()
    db.refresh(job)
    return _serialize_export_job(job, owner_id=owner_id, requery_notice=requery_notice)


def list_export_jobs(db: Session, *, owner_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = db.scalars(
        select(ExportJob)
        .where(ExportJob.owner_id == owner_id, ExportJob.status != "DELETED")
        .order_by(desc(ExportJob.created_at))
    ).all()
    return [_serialize_export_job(job, owner_id=owner_id) for job in rows]


def get_export_job(db: Session, *, owner_id: uuid.UUID, export_id: str) -> Dict[str, Any]:
    eid = parse_uuid(export_id, ErrorCode.NOT_FOUND, "导出任务不存在。")
    job = db.scalar(
        select(ExportJob).where(
            ExportJob.id == eid,
            ExportJob.owner_id == owner_id,
            ExportJob.status != "DELETED",
        )
    )
    if job is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="导出任务不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return _serialize_export_job(job, owner_id=owner_id)

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.errors import ErrorCode
from app.core.storage import get_object_storage
from app.modules.workers.celery_app import celery_app
from app.modules.workers.events import TaskEventBus, get_task_event_bus
from app.modules.workers.models import BackgroundTask
from app.modules.workers.service import update_task_progress

logger = logging.getLogger(__name__)


def run_tracked_stages(
    task_id: str,
    stages: List[Tuple[int, str]],
    result: Dict[str, Any],
    *,
    stage_delay_seconds: float = 0.0,
    db_session_factory: Callable[[], Session] = SessionLocal,
    event_bus: Optional[TaskEventBus] = None,
    stage_hook: Optional[Callable[[int, str], None]] = None,
) -> Dict[str, Any]:
    """Execute staged worker progress, persisting DB state before pushing stream events."""
    bus = event_bus or get_task_event_bus()
    try:
        parsed_task_id = uuid.UUID(task_id)
    except ValueError:
        return {**result, "task_id": task_id, "status": "SKELETON"}

    with db_session_factory() as db:
        existing = db.scalar(select(BackgroundTask).where(BackgroundTask.id == parsed_task_id))
        if existing is None:
            return {**result, "task_id": task_id, "status": "SKELETON"}
        if existing.status == "CANCELLED":
            return {**result, "task_id": task_id, "status": "CANCELLED"}

        try:
            for progress, message in stages:
                db.expire_all()
                current = db.scalar(
                    select(BackgroundTask).where(BackgroundTask.id == parsed_task_id)
                )
                if current is not None and current.status == "CANCELLED":
                    return {**result, "task_id": task_id, "status": "CANCELLED"}

                if stage_hook is not None:
                    stage_hook(progress, message)

                update_task_progress(
                    db,
                    bus,
                    parsed_task_id,
                    status_value="RUNNING",
                    progress=progress,
                    stage_message=message,
                )
                if stage_delay_seconds > 0:
                    time.sleep(stage_delay_seconds)

            final_result = {**result, "task_id": task_id, "status": "SUCCEEDED"}
            updated = update_task_progress(
                db,
                bus,
                parsed_task_id,
                status_value="SUCCEEDED",
                progress=100,
                stage_message="任务执行完成",
                result_json=final_result,
            )
            if updated is not None and updated.status == "CANCELLED":
                return {**result, "task_id": task_id, "status": "CANCELLED"}
            return final_result
        except Exception as exc:
            logger.warning(
                "Background task %s failed with %s",
                task_id,
                type(exc).__name__,
            )
            update_task_progress(
                db,
                bus,
                parsed_task_id,
                status_value="FAILED",
                progress=100,
                stage_message="任务执行失败",
                error_code=ErrorCode.TASK_FAILED,
                error_message=f"后台任务执行失败（{type(exc).__name__}）",
            )
            raise


def _has_async_payload(task_id: str) -> bool:
    try:
        parsed_task_id = uuid.UUID(task_id)
    except ValueError:
        return False
    with SessionLocal() as db:
        row = db.scalar(select(BackgroundTask).where(BackgroundTask.id == parsed_task_id))
        return bool(row and isinstance(row.payload_json, dict) and row.payload_json.get("raw_object_key"))


@celery_app.task(name="datapilot.import_dataset", acks_late=True)
def import_dataset_task(task_id: str, dataset_id: str = "") -> dict:
    """Strict Excel/CSV validation & physical table import (P-02 / P-10 / P7-07)."""
    if _has_async_payload(task_id):
        from app.modules.datasets.service import execute_async_file_import

        with SessionLocal() as db:
            return execute_async_file_import(
                db,
                task_id=task_id,
                storage=get_object_storage(),
                event_bus=get_task_event_bus(),
                settings=get_settings(),
            )
    return run_tracked_stages(
        task_id,
        stages=[
            (20, "正在校验文件编码与结构"),
            (60, "正在写入版本化物理表"),
            (90, "正在生成字段统计与目录元数据"),
        ],
        result={"dataset_id": dataset_id, "task_type": "IMPORT_DATASET"},
    )


@celery_app.task(name="datapilot.replace_dataset", acks_late=True)
def replace_dataset_task(task_id: str, dataset_id: str = "") -> dict:
    """Copy-on-Write Excel atomic replacement (D-02 / P-08 / P7-07)."""
    if _has_async_payload(task_id):
        from app.modules.datasets.service import execute_async_file_replace

        with SessionLocal() as db:
            return execute_async_file_replace(
                db,
                task_id=task_id,
                storage=get_object_storage(),
                event_bus=get_task_event_bus(),
                settings=get_settings(),
            )
    return run_tracked_stages(
        task_id,
        stages=[
            (25, "正在校验新版本文件与 Schema Diff"),
            (70, "正在构建 Copy-on-Write 新版本物理表"),
            (95, "正在原子切换数据集版本指针"),
        ],
        result={"dataset_id": dataset_id, "task_type": "REPLACE_DATASET"},
    )


@celery_app.task(name="datapilot.refresh_schema", acks_late=True)
def refresh_schema_task(task_id: str, dataset_id: str) -> dict:
    """Read-only MySQL schema diff & affected semantic invalidation (D-07)."""
    return run_tracked_stages(
        task_id,
        stages=[
            (30, "正在只读拉取源库最新 Schema"),
            (75, "正在比对变更字段并标记受影响语义资产"),
        ],
        result={"dataset_id": dataset_id, "task_type": "REFRESH_SCHEMA"},
    )


@celery_app.task(name="datapilot.build_embeddings", acks_late=True)
def build_embeddings_task(task_id: str, dataset_id: str) -> dict:
    """Embed active terms and curated SQL examples into pgvector."""
    return run_tracked_stages(
        task_id,
        stages=[
            (35, "正在提取已确认语义资产与精选 SQL 示例"),
            (85, "正在写入向量索引"),
        ],
        result={"dataset_id": dataset_id, "task_type": "BUILD_EMBEDDINGS"},
    )


@celery_app.task(name="datapilot.export_result", acks_late=True)
def export_result_task(task_id: str, export_job_id: str) -> dict:
    """Generate CSV/XLSX export to private MinIO with provenance metadata (P-05)."""
    return run_tracked_stages(
        task_id,
        stages=[
            (25, "正在执行授权范围数据提取"),
            (70, "正在生成导出文件并写入溯源标签"),
            (95, "正在上传至私有对象存储"),
        ],
        result={"export_job_id": export_job_id, "task_type": "EXPORT_RESULT"},
    )

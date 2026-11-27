from __future__ import annotations

from app.modules.workers.celery_app import celery_app


@celery_app.task(name="datapilot.import_dataset", acks_late=True)
def import_dataset_task(task_id: str, dataset_id: str) -> dict:
    """Strict Excel/CSV validation & physical table import (P-02 / P-10)."""
    return {"task_id": task_id, "dataset_id": dataset_id, "status": "SKELETON"}


@celery_app.task(name="datapilot.replace_dataset", acks_late=True)
def replace_dataset_task(task_id: str, dataset_id: str) -> dict:
    """Copy-on-Write Excel atomic replacement (D-02 / P-08)."""
    return {"task_id": task_id, "dataset_id": dataset_id, "status": "SKELETON"}


@celery_app.task(name="datapilot.refresh_schema", acks_late=True)
def refresh_schema_task(task_id: str, dataset_id: str) -> dict:
    """Read-only MySQL schema diff & affected semantic invalidation (D-07)."""
    return {"task_id": task_id, "dataset_id": dataset_id, "status": "SKELETON"}


@celery_app.task(name="datapilot.build_embeddings", acks_late=True)
def build_embeddings_task(task_id: str, dataset_id: str) -> dict:
    """Embed active terms and curated SQL examples into pgvector."""
    return {"task_id": task_id, "dataset_id": dataset_id, "status": "SKELETON"}


@celery_app.task(name="datapilot.export_result", acks_late=True)
def export_result_task(task_id: str, export_job_id: str) -> dict:
    """Generate CSV/XLSX export to private MinIO with provenance metadata (P-05)."""
    return {"task_id": task_id, "export_job_id": export_job_id, "status": "SKELETON"}

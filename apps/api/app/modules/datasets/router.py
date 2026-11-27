from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.core.errors import AppError, ErrorCode
from app.modules.datasets.schemas import (
    DatasetCreateRequest,
    DatasourceCreateRequest,
    DatasourceTestRequest,
)
from app.modules.identity.deps import get_current_active_user

router = APIRouter(tags=["datasets"], dependencies=[Depends(get_current_active_user)])


@router.get("/datasets")
async def list_datasets() -> dict:
    return {"items": [], "total": 0}


@router.post("/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(payload: DatasetCreateRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-01/P2-03 dataset creation pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"name": payload.name},
    )


@router.post("/datasets/import", status_code=status.HTTP_202_ACCEPTED)
async def import_dataset() -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-01 strict Excel/CSV import pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.post("/datasets/{dataset_id}/replace", status_code=status.HTTP_202_ACCEPTED)
async def replace_dataset(dataset_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-02 Copy-on-Write Excel replace pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"dataset_id": dataset_id},
    )


@router.get("/datasets/{dataset_id}/schema")
async def get_dataset_schema(dataset_id: str) -> dict:
    raise AppError(
        code=ErrorCode.DATASET_NOT_FOUND,
        message="Dataset not found.",
        status_code=status.HTTP_404_NOT_FOUND,
        details={"dataset_id": dataset_id},
    )


@router.post("/datasets/{dataset_id}/refresh", status_code=status.HTTP_202_ACCEPTED)
async def refresh_dataset_schema(dataset_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-03 MySQL schema refresh pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"dataset_id": dataset_id},
    )


@router.delete("/datasets/{dataset_id}", status_code=status.HTTP_202_ACCEPTED)
async def delete_dataset(dataset_id: str) -> dict:
    """Delete dataset & clean sensitive content without cascading datasource deletion (P-09)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-04 dataset deletion lifecycle pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"dataset_id": dataset_id},
    )


@router.post("/datasources/test")
async def test_datasource(payload: DatasourceTestRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-03 MySQL read-only & SSRF check pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.post("/datasources", status_code=status.HTTP_201_CREATED)
async def create_datasource(payload: DatasourceCreateRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-03 datasource creation pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.delete("/datasources/{datasource_id}")
async def delete_datasource(datasource_id: str) -> dict:
    """Delete datasource only when referencing dataset count == 0 (P-09)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-03 datasource reference guard pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"datasource_id": datasource_id},
    )

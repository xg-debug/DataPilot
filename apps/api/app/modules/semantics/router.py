from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.core.errors import AppError, ErrorCode
from app.modules.identity.deps import get_current_active_user
from app.modules.semantics.schemas import MetricUpsertRequest, TermUpsertRequest

router = APIRouter(
    prefix="/datasets/{dataset_id}",
    tags=["semantics"],
    dependencies=[Depends(get_current_active_user)],
)


@router.get("/terms")
async def list_terms(dataset_id: str) -> dict:
    return {"dataset_id": dataset_id, "items": []}


@router.post("/terms", status_code=status.HTTP_201_CREATED)
async def create_term(dataset_id: str, payload: TermUpsertRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 semantic terms pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.patch("/terms/{term_id}")
async def update_term(dataset_id: str, term_id: str, payload: TermUpsertRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 semantic terms pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.get("/metrics")
async def list_metrics(dataset_id: str) -> dict:
    return {"dataset_id": dataset_id, "items": []}


@router.post("/metrics", status_code=status.HTTP_201_CREATED)
async def create_metric(dataset_id: str, payload: MetricUpsertRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 metric definitions pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.patch("/metrics/{metric_id}")
async def update_metric(dataset_id: str, metric_id: str, payload: MetricUpsertRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 metric definitions pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.get("/relations")
async def list_relations(dataset_id: str) -> dict:
    return {"dataset_id": dataset_id, "items": []}


@router.post("/relations", status_code=status.HTTP_201_CREATED)
@router.patch("/relations/{relation_id}")
async def upsert_relation(dataset_id: str, relation_id: str = "") -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 table relation management pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.get("/sql-examples")
async def list_sql_examples(dataset_id: str) -> dict:
    return {"dataset_id": dataset_id, "items": []}


@router.post("/sql-examples", status_code=status.HTTP_201_CREATED)
@router.patch("/sql-examples/{example_id}")
async def upsert_sql_example(dataset_id: str, example_id: str = "") -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P2-04 / P5-03 curated SQL examples pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )

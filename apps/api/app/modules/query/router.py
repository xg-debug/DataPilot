from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.core.errors import AppError, ErrorCode
from app.modules.identity.deps import get_current_active_user
from app.modules.query.schemas import ClarifyRequest, ExportRequest, QueryStreamRequest

router = APIRouter(tags=["query"], dependencies=[Depends(get_current_active_user)])


@router.post("/query/stream")
async def stream_query(payload: QueryStreamRequest) -> dict:
    """Canonical natural-language query SSE endpoint (P-03 / D-05)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-04 FastAPI direct SSE query stream pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"session_id": payload.session_id, "dataset_id": payload.dataset_id},
    )


@router.post("/query/{query_id}/clarify")
async def clarify_query(query_id: str, payload: ClarifyRequest) -> dict:
    """Resume WAITING_CLARIFICATION turn via controlled new attempt (P-03)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-04 / P4-04 clarification resume pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"query_id": query_id},
    )


@router.post("/query/{query_id}/cancel")
async def cancel_query(query_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-04 idempotent query cancel pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"query_id": query_id},
    )


@router.get("/results/{result_id}")
async def get_result_summary(result_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-05 result summary pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"result_id": result_id},
    )


@router.get("/results/{result_id}/rows")
async def get_result_rows(result_id: str, page: int = 1, size: int = 200) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-05 paginated result rows pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"result_id": result_id, "page": page, "size": size},
    )


@router.get("/results/{result_id}/sql")
async def get_result_sql(result_id: str) -> dict:
    """Read-only SQL display/copy endpoint; V1 prohibits arbitrary SQL execution (P-04)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P3-05 read-only SQL inspection pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"result_id": result_id},
    )


@router.post("/results/{result_id}/export", status_code=status.HTTP_202_ACCEPTED)
async def export_result(result_id: str, payload: ExportRequest) -> dict:
    """Create CSV/XLSX export job with provenance tracking (P-05)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-02 export job pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"result_id": result_id, "format": payload.format.value},
    )


@router.get("/sessions")
async def list_sessions() -> dict:
    return {"items": [], "total": 0}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P4-04 session history pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"session_id": session_id},
    )


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-04 session deletion pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"session_id": session_id},
    )

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.core.errors import AppError, ErrorCode
from app.modules.analysis.schemas import RerunAnalysisRequest, SaveAnalysisRequest
from app.modules.identity.deps import get_current_active_user

router = APIRouter(
    prefix="/analyses",
    tags=["analysis"],
    dependencies=[Depends(get_current_active_user)],
)


@router.get("")
async def list_analyses() -> dict:
    return {"items": [], "total": 0}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_analysis(payload: SaveAnalysisRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 saved analysis creation pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"name": payload.name},
    )


@router.get("/{analysis_id}")
async def get_analysis(analysis_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 saved analysis detail pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"analysis_id": analysis_id},
    )


@router.patch("/{analysis_id}")
async def update_analysis(analysis_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 saved analysis update pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.delete("/{analysis_id}")
async def delete_analysis(analysis_id: str) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 saved analysis delete pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
    )


@router.post("/{analysis_id}/run")
async def run_analysis(analysis_id: str, payload: RerunAnalysisRequest) -> dict:
    """Re-run original definition or run temporary override without overwriting snapshot (D-08)."""
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 analysis rerun pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"analysis_id": analysis_id, "mode": payload.mode},
    )


@router.post("/{analysis_id}/save-as", status_code=status.HTTP_201_CREATED)
async def save_as_analysis(analysis_id: str, payload: SaveAnalysisRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-01 save-as new analysis pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"source_analysis_id": analysis_id, "name": payload.name},
    )

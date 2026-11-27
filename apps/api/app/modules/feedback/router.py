from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.core.errors import AppError, ErrorCode
from app.modules.feedback.schemas import CreateFeedbackRequest, PatchFeedbackRequest
from app.modules.identity.deps import get_current_active_user

router = APIRouter(tags=["feedback"], dependencies=[Depends(get_current_active_user)])


@router.post("/query/{query_id}/feedback", status_code=status.HTTP_201_CREATED)
async def create_feedback(query_id: str, payload: CreateFeedbackRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-03 query feedback submission pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"query_id": query_id, "feedback_type": payload.feedback_type},
    )


@router.get("/datasets/{dataset_id}/feedback")
async def list_dataset_feedback(dataset_id: str) -> dict:
    return {"dataset_id": dataset_id, "items": []}


@router.patch("/feedback/{feedback_id}")
async def patch_feedback(feedback_id: str, payload: PatchFeedbackRequest) -> dict:
    raise AppError(
        code=ErrorCode.NOT_IMPLEMENTED_YET,
        message="P5-03 feedback three-state transition pending implementation.",
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        details={"feedback_id": feedback_id, "action": payload.action},
    )

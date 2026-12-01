from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.feedback import service
from app.modules.feedback.schemas import CreateFeedbackRequest, PatchFeedbackRequest
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser

router = APIRouter(tags=["feedback"], dependencies=[Depends(get_current_active_user)])


@router.post("/query/{query_id}/feedback", status_code=status.HTTP_201_CREATED)
def create_feedback(
    query_id: str,
    payload: CreateFeedbackRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_feedback(
        db, owner_id=current_user.id, query_id=query_id, payload=payload
    )


@router.get("/feedback")
def list_user_feedback(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[Optional[str], Query(alias="status")] = None,
    dataset_id: Annotated[Optional[str], Query()] = None,
) -> dict:
    return service.list_user_feedback(
        db,
        owner_id=current_user.id,
        status_filter=status_filter,
        dataset_id=dataset_id,
    )


@router.get("/datasets/{dataset_id}/feedback")
def list_dataset_feedback(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.list_dataset_feedback(db, owner_id=current_user.id, dataset_id=dataset_id)


@router.patch("/feedback/{feedback_id}")
def patch_feedback(
    feedback_id: str,
    payload: PatchFeedbackRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.patch_feedback(
        db, owner_id=current_user.id, feedback_id=feedback_id, payload=payload
    )

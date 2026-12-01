from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.storage import ObjectStorage, get_object_storage
from app.modules.analysis import service
from app.modules.analysis.schemas import (
    RerunAnalysisRequest,
    SaveAnalysisRequest,
    UpdateAnalysisRequest,
)
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.query.execution.executor import MySQLQueryRunner, get_mysql_query_runner
from app.modules.query.generators.s1_direct import LLMClient, get_llm_client

router = APIRouter(
    prefix="/analyses",
    tags=["analysis"],
    dependencies=[Depends(get_current_active_user)],
)


@router.get("")
def list_analyses(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_saved_analyses(db, owner_id=current_user.id)
    return {"items": items, "total": len(items)}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_analysis(
    payload: SaveAnalysisRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_saved_analysis(db, owner_id=current_user.id, payload=payload)


@router.get("/{analysis_id}")
def get_analysis(
    analysis_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.get_saved_analysis(db, owner_id=current_user.id, analysis_id=analysis_id)


@router.patch("/{analysis_id}")
def update_analysis(
    analysis_id: str,
    payload: UpdateAnalysisRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_saved_analysis(
        db, owner_id=current_user.id, analysis_id=analysis_id, payload=payload
    )


@router.delete("/{analysis_id}")
def delete_analysis(
    analysis_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_saved_analysis(db, owner_id=current_user.id, analysis_id=analysis_id)


@router.post("/{analysis_id}/run")
def run_analysis(
    analysis_id: str,
    payload: RerunAnalysisRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    llm_client: Annotated[LLMClient, Depends(get_llm_client)],
    mysql_runner: Annotated[MySQLQueryRunner, Depends(get_mysql_query_runner)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> dict:
    """Re-run original definition or run temporary override without overwriting snapshot (D-08)."""
    return service.run_saved_analysis(
        db,
        owner_id=current_user.id,
        analysis_id=analysis_id,
        payload=payload,
        llm_client=llm_client,
        mysql_runner=mysql_runner,
        storage=storage,
    )


@router.post("/{analysis_id}/save-as", status_code=status.HTTP_201_CREATED)
def save_as_analysis(
    analysis_id: str,
    payload: SaveAnalysisRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.save_as_saved_analysis(
        db,
        owner_id=current_user.id,
        source_analysis_id=analysis_id,
        payload=payload,
    )

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser
from app.modules.semantics import service
from app.modules.semantics.schemas import (
    FieldBatchConfirmRequest,
    FieldUpdateRequest,
    MetricFormulaDraftRequest,
    MetricPatchRequest,
    MetricUpsertRequest,
    RelationPatchRequest,
    RelationUpsertRequest,
    RulePatchRequest,
    RuleUpsertRequest,
    SqlExampleConfirmRequest,
    SqlExamplePatchRequest,
    SqlExampleUpsertRequest,
    StageSqlFromTurnRequest,
    TermPatchRequest,
    TermUpsertRequest,
)

router = APIRouter(
    prefix="/datasets/{dataset_id}",
    tags=["semantics"],
    dependencies=[Depends(get_current_active_user)],
)


@router.get("/semantics/overview")
async def get_semantics_overview(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Return semantic asset overview & pending review counts (AC-11)."""
    return service.get_semantics_overview(db, current_user.id, dataset_id)


@router.patch("/fields/{field_id}")
async def update_field(
    dataset_id: str,
    field_id: str,
    payload: FieldUpdateRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Update field display name, business description, query permission, or status (AC-16)."""
    return service.update_field(
        db,
        owner_id=current_user.id,
        dataset_id=dataset_id,
        field_id=field_id,
        payload=payload,
    )


@router.post("/fields/batch-confirm")
async def batch_confirm_fields(
    dataset_id: str,
    payload: FieldBatchConfirmRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Batch-confirm selected low-risk fields while skipping sensitive fields (AC-12)."""
    return service.batch_confirm_low_risk_fields(
        db,
        owner_id=current_user.id,
        dataset_id=dataset_id,
        payload=payload,
    )


@router.get("/terms")
async def list_terms(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_terms(db, current_user.id, dataset_id)
    return {"dataset_id": dataset_id, "items": items, "total": len(items)}


@router.post("/terms", status_code=status.HTTP_201_CREATED)
async def create_term(
    dataset_id: str,
    payload: TermUpsertRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_term(db, current_user.id, dataset_id, payload)


@router.patch("/terms/{term_id}")
async def update_term(
    dataset_id: str,
    term_id: str,
    payload: TermPatchRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_term(db, current_user.id, dataset_id, term_id, payload)


@router.delete("/terms/{term_id}")
async def delete_term(
    dataset_id: str,
    term_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_term(db, current_user.id, dataset_id, term_id)


@router.get("/metrics")
async def list_metrics(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_metrics(db, current_user.id, dataset_id)
    return {"dataset_id": dataset_id, "items": items, "total": len(items)}


@router.post("/metrics", status_code=status.HTTP_201_CREATED)
async def create_metric(
    dataset_id: str,
    payload: MetricUpsertRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_metric(db, current_user.id, dataset_id, payload)


@router.post("/metrics/draft-formula")
async def draft_metric_formula_endpoint(
    dataset_id: str,
    payload: MetricFormulaDraftRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Draft declarative metric decomposition formula & orthogonal dimensions for human review (AC-64)."""
    return service.draft_metric_formula(db, current_user.id, dataset_id, payload)


@router.patch("/metrics/{metric_id}")
async def update_metric(
    dataset_id: str,
    metric_id: str,
    payload: MetricPatchRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_metric(db, current_user.id, dataset_id, metric_id, payload)


@router.delete("/metrics/{metric_id}")
async def delete_metric(
    dataset_id: str,
    metric_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_metric(db, current_user.id, dataset_id, metric_id)


@router.get("/relations")
async def list_relations(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_relations(db, current_user.id, dataset_id)
    return {"dataset_id": dataset_id, "items": items, "total": len(items)}


@router.post("/relations", status_code=status.HTTP_201_CREATED)
async def create_relation(
    dataset_id: str,
    payload: RelationUpsertRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_relation(db, current_user.id, dataset_id, payload)


@router.patch("/relations/{relation_id}")
async def update_relation(
    dataset_id: str,
    relation_id: str,
    payload: RelationPatchRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_relation(db, current_user.id, dataset_id, relation_id, payload)


@router.delete("/relations/{relation_id}")
async def delete_relation(
    dataset_id: str,
    relation_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_relation(db, current_user.id, dataset_id, relation_id)


@router.get("/sql-examples")
async def list_sql_examples(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_sql_examples(db, current_user.id, dataset_id)
    return {"dataset_id": dataset_id, "items": items, "total": len(items)}


@router.post("/sql-examples", status_code=status.HTTP_201_CREATED)
async def create_sql_example(
    dataset_id: str,
    payload: SqlExampleUpsertRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_sql_example(db, current_user.id, dataset_id, payload)


@router.patch("/sql-examples/{example_id}")
async def update_sql_example(
    dataset_id: str,
    example_id: str,
    payload: SqlExamplePatchRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_sql_example(db, current_user.id, dataset_id, example_id, payload)


@router.delete("/sql-examples/{example_id}")
async def delete_sql_example(
    dataset_id: str,
    example_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_sql_example(db, current_user.id, dataset_id, example_id)


@router.post("/sql-examples/stage-from-turn", status_code=status.HTTP_201_CREATED)
async def stage_sql_example_from_turn(
    dataset_id: str,
    payload: StageSqlFromTurnRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Send succeeded turn SQL into DRAFT Staging queue (never auto-activated, AC-63)."""
    return service.stage_sql_example_from_turn(db, current_user.id, dataset_id, payload)


@router.post("/sql-examples/{example_id}/confirm")
async def confirm_sql_example(
    dataset_id: str,
    example_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
    payload: Optional[SqlExampleConfirmRequest] = None,
) -> dict:
    """Confirm and activate a DRAFT/Staging SQL example and refresh vector index (AC-63)."""
    return service.confirm_sql_example(db, current_user.id, dataset_id, example_id, payload)


@router.get("/rules")
async def list_rules(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    items = service.list_rules(db, current_user.id, dataset_id)
    return {"dataset_id": dataset_id, "items": items, "total": len(items)}


@router.post("/rules", status_code=status.HTTP_201_CREATED)
async def create_rule(
    dataset_id: str,
    payload: RuleUpsertRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.create_rule(db, current_user.id, dataset_id, payload)


@router.patch("/rules/{rule_id}")
async def update_rule(
    dataset_id: str,
    rule_id: str,
    payload: RulePatchRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.update_rule(db, current_user.id, dataset_id, rule_id, payload)


@router.delete("/rules/{rule_id}")
async def delete_rule(
    dataset_id: str,
    rule_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    return service.delete_rule(db, current_user.id, dataset_id, rule_id)


@router.post("/semantics/sync-embeddings")
async def sync_dataset_semantic_embeddings(
    dataset_id: str,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Refresh vector index for all ACTIVE & authorized semantic items of this dataset."""
    return service.sync_embeddings_for_dataset(db, current_user.id, dataset_id)

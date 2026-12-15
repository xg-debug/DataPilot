from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import status
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import Dataset
from app.modules.datasets.service import get_owned_dataset, parse_uuid
from app.modules.feedback.models import QueryFeedback
from app.modules.feedback.schemas import CreateFeedbackRequest, PatchFeedbackRequest
from app.modules.query.models import QueryAttempt, QueryExecution, QueryPlanVersion, QueryTurn


def _serialize_feedback(
    fb: QueryFeedback,
    *,
    dataset_name: Optional[str] = None,
    question: str = "",
    sql_redacted: str = "",
) -> Dict[str, Any]:
    return {
        "id": str(fb.id),
        "dataset_id": str(fb.dataset_id) if fb.dataset_id else None,
        "dataset_name": dataset_name,
        "session_id": str(fb.session_id) if fb.session_id else None,
        "turn_id": str(fb.turn_id) if fb.turn_id else None,
        "execution_id": str(fb.execution_id) if fb.execution_id else None,
        "plan_version_id": str(fb.plan_version_id) if fb.plan_version_id else None,
        "question": question,
        "sql_redacted": sql_redacted,
        "feedback_type": fb.feedback_type,
        "reason_type": fb.reason_type,
        "comment": fb.comment,
        "status": fb.status,
        "resolution_type": fb.resolution_type,
        "resolution_note": fb.resolution_note,
        "resolved_at": fb.resolved_at.isoformat() if fb.resolved_at else None,
        "closed_at": fb.closed_at.isoformat() if fb.closed_at else None,
        "reopened_at": fb.reopened_at.isoformat() if fb.reopened_at else None,
        "history": fb.history_json,
        "created_at": fb.created_at.isoformat(),
        "updated_at": fb.updated_at.isoformat(),
    }


def _hydrate_feedback_item(db: Session, fb: QueryFeedback) -> Dict[str, Any]:
    dataset_name: Optional[str] = None
    q_text = ""
    sql_text = ""
    if fb.dataset_id:
        ds = db.scalar(select(Dataset).where(Dataset.id == fb.dataset_id))
        if ds:
            dataset_name = ds.name
    if fb.turn_id:
        turn = db.scalar(select(QueryTurn).where(QueryTurn.id == fb.turn_id))
        if turn:
            q_text = turn.question
    if fb.execution_id:
        ex = db.scalar(select(QueryExecution).where(QueryExecution.id == fb.execution_id))
        if ex:
            sql_text = ex.sql_redacted
    return _serialize_feedback(
        fb,
        dataset_name=dataset_name,
        question=q_text,
        sql_redacted=sql_text,
    )


def create_feedback(
    db: Session,
    *,
    owner_id: uuid.UUID,
    query_id: str,
    payload: CreateFeedbackRequest,
) -> Dict[str, Any]:
    """Record user feedback linked to turn, execution, and plan version; never auto-promote to SqlExample."""
    tid = parse_uuid(query_id, ErrorCode.NOT_FOUND, "查询轮次不存在。")
    turn = db.scalar(
        select(QueryTurn).where(QueryTurn.id == tid, QueryTurn.owner_id == owner_id)
    )
    if turn is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轮次不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    exec_row = None
    text_only = (turn.answer_json or {}).get("kind") in {
        "overview", "definition", "suggestions", "interpret", "explore",
    }
    if payload.execution_id is not None:
        eid = parse_uuid(payload.execution_id, ErrorCode.NOT_FOUND, "查询执行记录不存在。")
        exec_row = db.scalar(
            select(QueryExecution)
            .join(QueryAttempt, QueryExecution.attempt_id == QueryAttempt.id)
            .where(
                QueryExecution.id == eid,
                QueryAttempt.turn_id == turn.id,
                QueryAttempt.owner_id == owner_id,
            )
        )
    if exec_row is None and (not text_only or payload.execution_id is not None):
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询执行记录不存在或不属于该轮次。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    plan_ver = None
    if exec_row and exec_row.plan_version_id:
        plan_ver = db.scalar(
            select(QueryPlanVersion).where(QueryPlanVersion.id == exec_row.plan_version_id)
        )
    if plan_ver is None:
        plan_ver = db.scalar(
            select(QueryPlanVersion)
            .where(QueryPlanVersion.turn_id == turn.id)
            .order_by(desc(QueryPlanVersion.version_no))
        )

    now = datetime.now(timezone.utc)
    fb = QueryFeedback(
        owner_id=owner_id,
        dataset_id=turn.dataset_id,
        session_id=turn.session_id,
        turn_id=turn.id,
        execution_id=exec_row.id if exec_row else None,
        plan_version_id=plan_ver.id if plan_ver else None,
        feedback_type=payload.feedback_type,
        reason_type=payload.reason_type,
        comment=(payload.comment or "").strip(),
        status="PENDING",
        history_json=[
            {
                "action": "created",
                "status": "PENDING",
                "feedback_type": payload.feedback_type,
                "reason_type": payload.reason_type,
                "at": now.isoformat(),
            }
        ],
    )
    db.add(fb)
    db.commit()
    db.refresh(fb)
    ds = db.scalar(select(Dataset).where(Dataset.id == turn.dataset_id)) if turn.dataset_id else None
    return _serialize_feedback(
        fb,
        dataset_name=ds.name if ds else None,
        question=turn.question,
        sql_redacted=exec_row.sql_redacted if exec_row else None,
    )


def list_dataset_feedback(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(QueryFeedback)
        .where(
            QueryFeedback.dataset_id == dataset.id,
            QueryFeedback.owner_id == owner_id,
        )
        .order_by(desc(QueryFeedback.created_at))
    ).all()

    items = [_hydrate_feedback_item(db, fb) for fb in rows]
    return {"dataset_id": str(dataset.id), "items": items, "total": len(items)}


def list_user_feedback(
    db: Session,
    *,
    owner_id: uuid.UUID,
    status_filter: Optional[str] = None,
    dataset_id: Optional[str] = None,
) -> Dict[str, Any]:
    stmt = select(QueryFeedback).where(QueryFeedback.owner_id == owner_id)
    if status_filter:
        stmt = stmt.where(QueryFeedback.status == status_filter.strip().upper())
    if dataset_id:
        did = parse_uuid(dataset_id, ErrorCode.NOT_FOUND, "数据集不存在。")
        stmt = stmt.where(QueryFeedback.dataset_id == did)
    rows = db.scalars(stmt.order_by(desc(QueryFeedback.created_at))).all()
    items = [_hydrate_feedback_item(db, fb) for fb in rows]
    return {"items": items, "total": len(items)}


def patch_feedback(
    db: Session,
    *,
    owner_id: uuid.UUID,
    feedback_id: str,
    payload: PatchFeedbackRequest,
) -> Dict[str, Any]:
    """Enforce PENDING -> RESOLVED -> CLOSED + reopen audit trail without auto-training SqlExample."""
    fid = parse_uuid(feedback_id, ErrorCode.NOT_FOUND, "反馈记录不存在。")
    fb = db.scalar(
        select(QueryFeedback).where(
            QueryFeedback.id == fid,
            QueryFeedback.owner_id == owner_id,
        )
    )
    if fb is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="反馈记录不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    now = datetime.now(timezone.utc)
    history = list(fb.history_json or [])

    if payload.action == "resolve":
        if payload.resolution_type is None or not (payload.resolution_note or "").strip():
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="处理反馈必须填写处理结论类型（FIXED / NO_FIX_NEEDED）与处理说明（AC-54）。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        fb.status = "RESOLVED"
        fb.resolution_type = payload.resolution_type.value
        fb.resolution_note = payload.resolution_note.strip()
        fb.resolved_at = now
        history.append(
            {
                "action": "resolve",
                "status": "RESOLVED",
                "resolution_type": fb.resolution_type,
                "resolution_note": fb.resolution_note,
                "at": now.isoformat(),
            }
        )
    elif payload.action == "close":
        if fb.status != "RESOLVED":
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="仅处于 RESOLVED（已处理）状态的反馈才可关闭为 CLOSED。",
                status_code=status.HTTP_409_CONFLICT,
            )
        fb.status = "CLOSED"
        fb.closed_at = now
        history.append({"action": "close", "status": "CLOSED", "at": now.isoformat()})
    else:
        # reopen from CLOSED or RESOLVED -> PENDING, preserving previous conclusion in history
        if fb.status not in {"CLOSED", "RESOLVED"}:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="仅已处理或已关闭的反馈才可重新打开。",
                status_code=status.HTTP_409_CONFLICT,
            )
        fb.status = "PENDING"
        fb.reopened_at = now
        history.append(
            {
                "action": "reopen",
                "status": "PENDING",
                "previous_resolution_type": fb.resolution_type,
                "previous_resolution_note": fb.resolution_note,
                "at": now.isoformat(),
            }
        )

    fb.history_json = history
    db.commit()
    db.refresh(fb)
    return _hydrate_feedback_item(db, fb)

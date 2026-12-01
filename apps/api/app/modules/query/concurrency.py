from __future__ import annotations

import threading
import uuid
from functools import lru_cache
from typing import Dict, Set

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.query.models import QueryAttempt


class QueryConcurrencyManager:
    """Atomic per-session mutual exclusion and per-user concurrency limiter (P-03 / AC-47 / AC-48)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_by_user: Dict[uuid.UUID, Set[uuid.UUID]] = {}
        self._active_by_session: Dict[uuid.UUID, uuid.UUID] = {}
        self._cancelled_ids: Set[uuid.UUID] = set()

    def reset(self) -> None:
        with self._lock:
            self._active_by_user.clear()
            self._active_by_session.clear()
            self._cancelled_ids.clear()

    def try_acquire(
        self,
        db: Session,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        attempt_id: uuid.UUID,
        max_active_per_user: int,
    ) -> None:
        with self._lock:
            # 1. Same-session exclusion (in-memory + persisted RUNNING rows)
            existing_mem = self._active_by_session.get(session_id)
            if existing_mem is not None and existing_mem != attempt_id:
                raise AppError(
                    code=ErrorCode.SESSION_QUERY_IN_PROGRESS,
                    message="当前会话已有正在执行的查询，请等待完成或取消后再提交新问题。",
                    status_code=status.HTTP_409_CONFLICT,
                )

            db_session_running = db.scalar(
                select(QueryAttempt.id).where(
                    QueryAttempt.session_id == session_id,
                    QueryAttempt.status == "RUNNING",
                    QueryAttempt.id != attempt_id,
                )
            )
            if db_session_running is not None:
                raise AppError(
                    code=ErrorCode.SESSION_QUERY_IN_PROGRESS,
                    message="当前会话已有正在执行的查询，请等待完成或取消后再提交新问题。",
                    status_code=status.HTTP_409_CONFLICT,
                )

            # 2. Cross-session per-user quota (P-10 / AC-47)
            mem_user_active = set(self._active_by_user.get(user_id, set()))
            db_user_running = int(
                db.scalar(
                    select(func.count(QueryAttempt.id)).where(
                        QueryAttempt.owner_id == user_id,
                        QueryAttempt.status == "RUNNING",
                        QueryAttempt.id != attempt_id,
                    )
                )
                or 0
            )
            effective_active = max(len(mem_user_active - {attempt_id}), db_user_running)
            if effective_active >= max_active_per_user:
                raise AppError(
                    code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                    message=f"并发查询数量已达上限（最多 {max_active_per_user} 个活跃查询），请稍后再试。",
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                )

            self._active_by_session[session_id] = attempt_id
            self._active_by_user.setdefault(user_id, set()).add(attempt_id)

    def release(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        attempt_id: uuid.UUID,
    ) -> None:
        with self._lock:
            if self._active_by_session.get(session_id) == attempt_id:
                del self._active_by_session[session_id]
            user_set = self._active_by_user.get(user_id)
            if user_set is not None:
                user_set.discard(attempt_id)
                if not user_set:
                    del self._active_by_user[user_id]

    def mark_cancelled(self, target_id: uuid.UUID) -> None:
        with self._lock:
            self._cancelled_ids.add(target_id)

    def is_cancelled(self, *target_ids: uuid.UUID) -> bool:
        with self._lock:
            return any(tid in self._cancelled_ids for tid in target_ids)


@lru_cache(maxsize=1)
def get_concurrency_manager() -> QueryConcurrencyManager:
    return QueryConcurrencyManager()

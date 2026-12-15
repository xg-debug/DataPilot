from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.query.retrieval.embeddings import EmbeddingClient
from app.modules.query.retrieval.hybrid_search import (
    _extract_ngrams,
    hybrid_retrieve,
)
from app.modules.query.schemas import ResolvedQueryPlan
from app.modules.semantics.models import SqlExample


def retrieve_few_shot_examples(
    db: Session,
    *,
    dataset_id: uuid.UUID,
    dialect: str,
    question: str,
    plan: Optional[ResolvedQueryPlan] = None,
    top_k: Optional[int] = None,
    owner_id: Optional[uuid.UUID] = None,
    embedding_client: Optional[EmbeddingClient] = None,
    cached_scores: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
    """Retrieve strictly human-confirmed ACTIVE SQL examples via RRF hybrid search or lexical fallback (AC-36/55/61/63)."""
    settings = get_settings()
    limit_k = max(1, min(top_k or settings.few_shot_top_k, settings.few_shot_max_k))
    target_dialect = "mysql" if dialect == "mysql" else "postgresql"

    candidates = db.scalars(
        select(SqlExample).where(
            SqlExample.dataset_id == dataset_id,
            SqlExample.dialect == target_dialect,
            SqlExample.status == "ACTIVE",
            SqlExample.human_confirmed.is_(True),
        )
    ).all()
    if not candidates:
        return []

    rrf_scores = dict(cached_scores or {})
    if owner_id is not None and cached_scores is None:
        retrieved = hybrid_retrieve(
            db,
            owner_id=owner_id,
            dataset_id=dataset_id,
            question=question,
            dialect=target_dialect,
            top_k_examples=limit_k,
            embedding_client=embedding_client,
        )
        for item in retrieved.get("few_shot_examples", []):
            rrf_scores[str(item["id"])] = float(item.get("rrf_score") or 0.0)

    q_grams = _extract_ngrams(question)
    metric_aliases = (
        {mr.alias.lower() for mr in plan.metric_refs if mr.alias} if plan is not None else set()
    )

    scored: List[tuple[float, SqlExample]] = []
    for ex in candidates:
        ex_text = f"{ex.question} {ex.business_note}"
        ex_grams = _extract_ngrams(ex_text)
        overlap = len(q_grams & ex_grams)
        union = max(1, len(q_grams | ex_grams))
        score = rrf_scores.get(str(ex.id), 0.0) * 10.0 + (overlap / union)
        sql_low = ex.sql_text.lower()
        for alias in metric_aliases:
            if len(alias) >= 2 and (alias in ex_text.lower() or alias in sql_low):
                score += 0.35
        scored.append((score, ex))

    scored.sort(key=lambda item: (item[0], item[1].confirmed_at or item[1].created_at), reverse=True)
    return [
        {
            "id": str(ex.id),
            "question": ex.question,
            "sql_text": ex.sql_text,
            "business_note": ex.business_note,
            "dialect": ex.dialect,
        }
        for _, ex in scored[:limit_k]
    ]

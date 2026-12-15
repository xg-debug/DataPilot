from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import httpx
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.datasets.models import DatasetField, DatasetTable
from app.modules.query.retrieval.embeddings import (
    EmbeddingClient,
    cosine_similarity,
    format_pgvector_literal,
    get_embedding_client,
)
from app.modules.semantics.models import (
    MetricDefinition,
    SemanticEmbedding,
    SemanticRule,
    SemanticTerm,
    SqlExample,
    TableRelation,
)

_RRF_K = 60


def _extract_ngrams(text_value: str) -> Set[str]:
    cleaned = (text_value or "").strip().lower()
    if not cleaned:
        return set()
    tokens: Set[str] = set()
    for seg in re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]+", cleaned):
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            tokens.update(seg)
            for idx in range(len(seg) - 1):
                tokens.add(seg[idx : idx + 2])
        else:
            tokens.add(seg)
    return tokens


def _lexical_overlap_score(query_grams: Set[str], doc_text: str) -> float:
    if not query_grams:
        return 0.0
    doc_grams = _extract_ngrams(doc_text)
    if not doc_grams:
        return 0.0
    overlap = len(query_grams & doc_grams)
    if overlap == 0:
        return 0.0
    return overlap / max(1, len(query_grams | doc_grams))


def _content_hash(content: str, model_name: str) -> str:
    return hashlib.sha256(f"{model_name}\n{content}".encode()).hexdigest()


def _has_pgvector_column(db: Session) -> bool:
    if db.get_bind().dialect.name != "postgresql":
        return False
    row = db.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'semantic_embedding' AND column_name = 'embedding_vec'"
        )
    ).first()
    return row is not None


def _collect_indexable_items(
    db: Session,
    *,
    dataset_id: uuid.UUID,
) -> List[Tuple[str, str, str]]:
    """Collect active, authorized semantic objects (strictly excluding drafts and forbidden fields)."""
    items: List[Tuple[str, str, str]] = []
    tables = db.scalars(
        select(DatasetTable).where(
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
        )
    ).all()
    fields = db.scalars(
        select(DatasetField)
        .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
        .where(
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
            DatasetField.is_active.is_(True),
            DatasetField.is_query_allowed.is_(True),
        )
    ).all()
    fields_by_table: Dict[uuid.UUID, List[DatasetField]] = {}
    for fld in fields:
        fields_by_table.setdefault(fld.table_id, []).append(fld)

    metrics = db.scalars(
        select(MetricDefinition).where(
            MetricDefinition.dataset_id == dataset_id,
            MetricDefinition.status == "ACTIVE",
        )
    ).all()
    metrics_by_table: Dict[uuid.UUID, List[MetricDefinition]] = {}
    for metric in metrics:
        metrics_by_table.setdefault(metric.table_id, []).append(metric)

    for tbl in tables:
        col_summaries = ", ".join(
            f"{f.display_name or f.physical_name}({f.physical_name})"
            for f in fields_by_table.get(tbl.id, [])
        )
        metric_summaries = ", ".join(
            f"{m.name} {m.description}" for m in metrics_by_table.get(tbl.id, [])
        )
        items.append(
            (
                "TABLE",
                str(tbl.id),
                f"表 {tbl.display_name} {tbl.physical_name} {(tbl.comment or '')[:200]}: 字段[{col_summaries}] 指标[{metric_summaries}]",
            )
        )

    for fld in fields:
        items.append(
            (
                "FIELD",
                str(fld.id),
                f"字段 {fld.display_name} {fld.physical_name} {fld.data_type} {fld.business_description}",
            )
        )

    for metric in metrics:
        items.append(
            (
                "METRIC",
                str(metric.id),
                f"指标 {metric.name} {metric.aggregation} {metric.description}",
            )
        )

    terms = db.scalars(
        select(SemanticTerm).where(
            SemanticTerm.dataset_id == dataset_id,
            SemanticTerm.status == "ACTIVE",
        )
    ).all()
    for term in terms:
        aliases = " ".join(str(a) for a in (term.aliases or []))
        items.append(
            (
                "TERM",
                str(term.id),
                f"术语 {term.name} {aliases} {term.description}",
            )
        )

    rules = db.scalars(
        select(SemanticRule).where(
            SemanticRule.dataset_id == dataset_id,
            SemanticRule.status == "ACTIVE",
        )
    ).all()
    for rule in rules:
        items.append(
            (
                "RULE",
                str(rule.id),
                f"规则 {rule.name} {rule.description}",
            )
        )

    examples = db.scalars(
        select(SqlExample).where(
            SqlExample.dataset_id == dataset_id,
            SqlExample.status == "ACTIVE",
            SqlExample.human_confirmed.is_(True),
        )
    ).all()
    for ex in examples:
        items.append(
            (
                "SQL_EXAMPLE",
                str(ex.id),
                f"示例 {ex.question} {ex.business_note}",
            )
        )

    return items


def sync_dataset_embeddings(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: uuid.UUID,
    embedding_client: Optional[EmbeddingClient] = None,
) -> Dict[str, Any]:
    """Synchronize owner-isolated embeddings for all ACTIVE/confirmed semantic objects."""
    client = embedding_client or get_embedding_client()
    items = _collect_indexable_items(db, dataset_id=dataset_id)
    active_keys = {(t_type, t_id) for t_type, t_id, _ in items}

    existing_rows = db.scalars(
        select(SemanticEmbedding).where(
            SemanticEmbedding.owner_id == owner_id,
            SemanticEmbedding.dataset_id == dataset_id,
        )
    ).all()
    existing_map: Dict[Tuple[str, str], SemanticEmbedding] = {}
    removed_count = 0
    for row in existing_rows:
        key = (row.target_type, row.target_id)
        if key not in active_keys:
            db.delete(row)
            removed_count += 1
        else:
            existing_map[key] = row

    if not items:
        db.flush()
        return {"indexed": 0, "updated": 0, "removed": removed_count, "degraded": False}

    probe_model = getattr(client, "_model_name", None) or get_settings().embedding_model
    to_embed: List[Tuple[str, str, str]] = []
    for t_type, t_id, content in items:
        existing = existing_map.get((t_type, t_id))
        expected_hash = _content_hash(content, probe_model)
        if (
            existing is None
            or existing.content_hash != expected_hash
            or not existing.embedding_json
        ):
            to_embed.append((t_type, t_id, content))

    if not to_embed:
        db.flush()
        return {
            "indexed": len(items),
            "updated": 0,
            "removed": removed_count,
            "degraded": False,
        }

    try:
        vectors, actual_model = client.embed_texts([entry[2] for entry in to_embed])
    except (httpx.HTTPError, ValueError, RuntimeError):
        db.flush()
        return {
            "indexed": len(items),
            "updated": 0,
            "removed": removed_count,
            "degraded": True,
        }

    pgvector_enabled = _has_pgvector_column(db)
    target_dim = get_settings().embedding_dimensions
    updated_count = 0

    for (t_type, t_id, content), vec in zip(to_embed, vectors):
        c_hash = _content_hash(content, actual_model)
        existing = existing_map.get((t_type, t_id))
        if existing is None:
            existing = SemanticEmbedding(
                id=uuid.uuid4(),
                owner_id=owner_id,
                dataset_id=dataset_id,
                target_type=t_type,
                target_id=t_id,
                content_text=content,
                content_hash=c_hash,
                embedding_json=vec,
                embedding_model=actual_model,
            )
            db.add(existing)
            db.flush()
        else:
            existing.content_text = content
            existing.content_hash = c_hash
            existing.embedding_json = vec
            existing.embedding_model = actual_model
            db.flush()

        if pgvector_enabled and len(vec) == target_dim:
            db.execute(
                text(
                    "UPDATE semantic_embedding SET embedding_vec = CAST(:vec AS vector) "
                    "WHERE id = :row_id"
                ),
                {"vec": format_pgvector_literal(vec), "row_id": existing.id},
            )
        updated_count += 1

    db.flush()
    return {
        "indexed": len(items),
        "updated": updated_count,
        "removed": removed_count,
        "degraded": False,
    }


def _active_target_ids_by_type(
    db: Session, *, dataset_id: uuid.UUID, dialect: str
) -> Dict[str, Set[str]]:
    """Build strict allowlists from live tables so drafts/unconfirmed items can never leak."""
    tables = {
        str(t)
        for t in db.scalars(
            select(DatasetTable.id).where(
                DatasetTable.dataset_id == dataset_id,
                DatasetTable.is_active.is_(True),
            )
        ).all()
    }
    fields = {
        str(f)
        for f in db.scalars(
            select(DatasetField.id)
            .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
            .where(
                DatasetTable.dataset_id == dataset_id,
                DatasetTable.is_active.is_(True),
                DatasetField.is_active.is_(True),
                DatasetField.is_query_allowed.is_(True),
            )
        ).all()
    }
    metrics = {
        str(m)
        for m in db.scalars(
            select(MetricDefinition.id).where(
                MetricDefinition.dataset_id == dataset_id,
                MetricDefinition.status == "ACTIVE",
            )
        ).all()
    }
    terms = {
        str(t)
        for t in db.scalars(
            select(SemanticTerm.id).where(
                SemanticTerm.dataset_id == dataset_id,
                SemanticTerm.status == "ACTIVE",
            )
        ).all()
    }
    rules = {
        str(r)
        for r in db.scalars(
            select(SemanticRule.id).where(
                SemanticRule.dataset_id == dataset_id,
                SemanticRule.status == "ACTIVE",
            )
        ).all()
    }
    target_dialect = "mysql" if dialect == "mysql" else "postgresql"
    examples = {
        str(e)
        for e in db.scalars(
            select(SqlExample.id).where(
                SqlExample.dataset_id == dataset_id,
                SqlExample.dialect == target_dialect,
                SqlExample.status == "ACTIVE",
                SqlExample.human_confirmed.is_(True),
            )
        ).all()
    }
    return {
        "TABLE": tables,
        "FIELD": fields,
        "METRIC": metrics,
        "TERM": terms,
        "RULE": rules,
        "SQL_EXAMPLE": examples,
    }


def _rrf_rank_candidates(
    *,
    query_vec: Optional[List[float]],
    query_grams: Set[str],
    candidates: Iterable[Tuple[str, str, List[float], Optional[float]]],
) -> List[Dict[str, Any]]:
    """Compute Reciprocal Rank Fusion over vector similarity and lexical overlap."""
    rows = list(candidates)
    if not rows:
        return []

    vec_scored: List[Tuple[float, int]] = []
    lex_scored: List[Tuple[float, int]] = []
    for idx, (_tid, content_text, emb_json, precomputed_sim) in enumerate(rows):
        sim = precomputed_sim
        if sim is None and query_vec and emb_json:
            sim = cosine_similarity(query_vec, emb_json)
        if sim is not None and sim > 0:
            vec_scored.append((float(sim), idx))
        lex = _lexical_overlap_score(query_grams, content_text)
        if lex > 0:
            lex_scored.append((lex, idx))

    vec_scored.sort(key=lambda pair: pair[0], reverse=True)
    lex_scored.sort(key=lambda pair: pair[0], reverse=True)

    vec_ranks = {idx: rank + 1 for rank, (_score, idx) in enumerate(vec_scored)}
    lex_ranks = {idx: rank + 1 for rank, (_score, idx) in enumerate(lex_scored)}
    vec_sims = {idx: score for score, idx in vec_scored}
    lex_sims = {idx: score for score, idx in lex_scored}

    fused: List[Dict[str, Any]] = []
    for idx, (tid, _content_text, _emb_json, _pre) in enumerate(rows):
        vr = vec_ranks.get(idx)
        lr = lex_ranks.get(idx)
        rrf = (1.0 / (_RRF_K + vr) if vr else 0.0) + (1.0 / (_RRF_K + lr) if lr else 0.0)
        fused.append(
            {
                "target_id": tid,
                "rrf_score": round(rrf, 6),
                "vector_rank": vr,
                "lexical_rank": lr,
                "vector_similarity": round(vec_sims.get(idx, 0.0), 4),
                "lexical_overlap": round(lex_sims.get(idx, 0.0), 4),
            }
        )
    fused.sort(key=lambda item: item["rrf_score"], reverse=True)
    return fused


def hybrid_retrieve(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: uuid.UUID,
    question: str,
    dialect: str,
    top_k_tables: int = 5,
    top_k_examples: int = 3,
    embedding_client: Optional[EmbeddingClient] = None,
) -> Dict[str, Any]:
    """Run tenant-isolated pgvector + lexical RRF hybrid search & Schema Linking pruning (AC-61)."""
    allowlists = _active_target_ids_by_type(db, dataset_id=dataset_id, dialect=dialect)
    all_table_ids = allowlists["TABLE"]
    total_tables = len(all_table_ids)

    emb_rows = db.scalars(
        select(SemanticEmbedding).where(
            SemanticEmbedding.owner_id == owner_id,
            SemanticEmbedding.dataset_id == dataset_id,
        )
    ).all()

    if not emb_rows and total_tables > 0:
        sync_dataset_embeddings(
            db,
            owner_id=owner_id,
            dataset_id=dataset_id,
            embedding_client=embedding_client,
        )
        emb_rows = db.scalars(
            select(SemanticEmbedding).where(
                SemanticEmbedding.owner_id == owner_id,
                SemanticEmbedding.dataset_id == dataset_id,
            )
        ).all()

    query_vec: Optional[List[float]] = None
    embedding_degraded = False
    client = embedding_client or get_embedding_client()
    try:
        vecs, _model = client.embed_texts([question])
        query_vec = vecs[0] if vecs else None
    except (httpx.HTTPError, ValueError, RuntimeError):
        embedding_degraded = True

    pg_vec_sims: Dict[Tuple[str, str], float] = {}
    settings = get_settings()
    if (
        query_vec
        and len(query_vec) == settings.embedding_dimensions
        and _has_pgvector_column(db)
    ):
        pg_rows = db.execute(
            text(
                "SELECT target_type, target_id, 1 - (embedding_vec <=> CAST(:q_vec AS vector)) AS sim "
                "FROM semantic_embedding "
                "WHERE owner_id = :owner_id AND dataset_id = :dataset_id AND embedding_vec IS NOT NULL"
            ),
            {
                "q_vec": format_pgvector_literal(query_vec),
                "owner_id": owner_id,
                "dataset_id": dataset_id,
            },
        ).all()
        for t_type, t_id, sim in pg_rows:
            if sim is not None:
                pg_vec_sims[(str(t_type), str(t_id))] = float(sim)

    grouped: Dict[str, List[Tuple[str, str, List[float], Optional[float]]]] = {}
    for row in emb_rows:
        if row.target_id not in allowlists.get(row.target_type, set()):
            continue
        pre_sim = pg_vec_sims.get((row.target_type, row.target_id))
        grouped.setdefault(row.target_type, []).append(
            (row.target_id, row.content_text, list(row.embedding_json or []), pre_sim)
        )

    # Appended tables must be discoverable immediately, even with a partial vector index.
    indexed = {(kind, item[0]) for kind, items in grouped.items() for item in items}
    if any(("TABLE", tid) not in indexed for tid in all_table_ids):
        for t_type, t_id, content in _collect_indexable_items(db, dataset_id=dataset_id):
            if (t_type, t_id) not in indexed and t_id in allowlists.get(t_type, set()):
                grouped.setdefault(t_type, []).append((t_id, content, [], None))

    query_grams = _extract_ngrams(question)
    table_ranked = _rrf_rank_candidates(
        query_vec=query_vec,
        query_grams=query_grams,
        candidates=grouped.get("TABLE", []),
    )
    metric_ranked = _rrf_rank_candidates(
        query_vec=query_vec,
        query_grams=query_grams,
        candidates=grouped.get("METRIC", []),
    )
    term_ranked = _rrf_rank_candidates(
        query_vec=query_vec,
        query_grams=query_grams,
        candidates=grouped.get("TERM", []),
    )
    rule_ranked = _rrf_rank_candidates(
        query_vec=query_vec,
        query_grams=query_grams,
        candidates=grouped.get("RULE", []),
    )
    example_ranked = _rrf_rank_candidates(
        query_vec=query_vec,
        query_grams=query_grams,
        candidates=grouped.get("SQL_EXAMPLE", []),
    )

    selected_table_ids = [
        item["target_id"] for item in table_ranked[: max(1, top_k_tables)] if item["rrf_score"] > 0
    ]
    if not selected_table_ids and all_table_ids:
        selected_table_ids = [
            item["target_id"] for item in table_ranked[: max(1, top_k_tables)]
        ] or sorted(all_table_ids)[: max(1, top_k_tables)]

    # Keep active relation neighbors connected to selected tables for safe JOIN planning
    if selected_table_ids and total_tables > len(selected_table_ids):
        selected_set = set(selected_table_ids)
        active_rels = db.scalars(
            select(TableRelation).where(
                TableRelation.dataset_id == dataset_id,
                TableRelation.status == "ACTIVE",
            )
        ).all()
        for rel in active_rels:
            lt, rt = str(rel.left_table_id), str(rel.right_table_id)
            if (
                lt in selected_set
                and rt in all_table_ids
                and rt not in selected_set
                and len(selected_table_ids) < max(top_k_tables, 1) + 2
            ):
                selected_table_ids.append(rt)
                selected_set.add(rt)
            elif (
                rt in selected_set
                and lt in all_table_ids
                and lt not in selected_set
                and len(selected_table_ids) < max(top_k_tables, 1) + 2
            ):
                selected_table_ids.append(lt)
                selected_set.add(lt)

    compression_ratio = (
        round(max(0.0, (total_tables - len(selected_table_ids)) / total_tables), 4)
        if total_tables > 0
        else 0.0
    )

    # Hydrate authorized few-shot examples in RRF rank order
    top_ex_ids = [item["target_id"] for item in example_ranked[: max(1, top_k_examples)]]
    few_shot_examples: List[Dict[str, Any]] = []
    if top_ex_ids:
        ex_uuid_map = {uuid.UUID(eid): eid for eid in top_ex_ids}
        ex_rows = db.scalars(
            select(SqlExample).where(
                SqlExample.id.in_(list(ex_uuid_map.keys())),
                SqlExample.dataset_id == dataset_id,
                SqlExample.status == "ACTIVE",
                SqlExample.human_confirmed.is_(True),
            )
        ).all()
        by_id = {str(ex.id): ex for ex in ex_rows}
        score_map = {item["target_id"]: item for item in example_ranked}
        for eid in top_ex_ids:
            ex = by_id.get(eid)
            if ex is None:
                continue
            meta = score_map.get(eid, {})
            few_shot_examples.append(
                {
                    "id": str(ex.id),
                    "question": ex.question,
                    "sql_text": ex.sql_text,
                    "business_note": ex.business_note,
                    "dialect": ex.dialect,
                    "rrf_score": meta.get("rrf_score", 0.0),
                }
            )

    return {
        "selected_table_ids": selected_table_ids,
        "total_tables": total_tables,
        "selected_tables_count": len(selected_table_ids),
        "schema_compression_ratio": compression_ratio,
        "table_rankings": table_ranked[: max(1, top_k_tables)],
        "matched_metric_ids": [m["target_id"] for m in metric_ranked[:5] if m["rrf_score"] > 0],
        "matched_term_ids": [t["target_id"] for t in term_ranked[:5] if t["rrf_score"] > 0],
        "matched_rule_ids": [r["target_id"] for r in rule_ranked[:5] if r["rrf_score"] > 0],
        "few_shot_examples": few_shot_examples,
        "embedding_degraded": embedding_degraded,
    }


def delete_dataset_embeddings(db: Session, *, dataset_id: uuid.UUID) -> int:
    res = db.execute(delete(SemanticEmbedding).where(SemanticEmbedding.dataset_id == dataset_id))
    return int(res.rowcount or 0)

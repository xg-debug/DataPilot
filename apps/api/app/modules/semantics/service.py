from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import sqlglot
from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import exp

from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import Dataset, DatasetField, DatasetTable
from app.modules.datasets.service import get_owned_dataset, parse_uuid
from app.modules.semantics.models import (
    MetricDefinition,
    SemanticTerm,
    SqlExample,
    TableRelation,
)
from app.modules.semantics.schemas import (
    FieldBatchConfirmRequest,
    FieldUpdateRequest,
    MetricPatchRequest,
    MetricUpsertRequest,
    RelationPatchRequest,
    RelationUpsertRequest,
    SqlExamplePatchRequest,
    SqlExampleUpsertRequest,
    TermPatchRequest,
    TermUpsertRequest,
)

_FORBIDDEN_AST_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Command,
    exp.Merge,
    exp.Grant,
    exp.TruncateTable,
)


def _validate_readonly_example_sql(sql_text: str, dialect: str) -> None:
    sqlglot_dialect = "postgres" if dialect == "postgresql" else dialect
    try:
        parsed = sqlglot.parse(sql_text, read=sqlglot_dialect)
    except sqlglot.errors.ParseError as exc:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="SQL 示例语法解析失败，仅支持单条只读 SELECT/CTE 查询。",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    statements = [stmt for stmt in parsed if stmt is not None]
    if len(statements) != 1:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="SQL 示例仅允许单条查询语句，禁止多语句。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    root = statements[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="SQL 示例仅允许只读 SELECT 查询（禁止 DML/DDL）。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_AST_NODES):
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message="SQL 示例包含非只读操作，已被安全策略拦截。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )


def _get_dataset_table(db: Session, dataset_id: uuid.UUID, table_id_str: str) -> DatasetTable:
    tid = parse_uuid(table_id_str, ErrorCode.VALIDATION_ERROR, "引用的数据表 ID 不合法。")
    tbl = db.scalar(
        select(DatasetTable).where(
            DatasetTable.id == tid,
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
        )
    )
    if tbl is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="引用的数据表不属于当前数据集或已失效。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return tbl


def _get_dataset_field(
    db: Session,
    dataset_id: uuid.UUID,
    field_id_str: str,
    *,
    expected_table_id: Optional[uuid.UUID] = None,
) -> DatasetField:
    fid = parse_uuid(field_id_str, ErrorCode.VALIDATION_ERROR, "引用的字段 ID 不合法。")
    row = db.scalar(
        select(DatasetField)
        .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
        .where(
            DatasetField.id == fid,
            DatasetField.is_active.is_(True),
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
        )
    )
    if row is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="引用的字段不属于当前数据集或已失效。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if expected_table_id is not None and row.table_id != expected_table_id:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="引用字段与目标表不匹配。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return row


def _serialize_field(f: DatasetField) -> Dict[str, Any]:
    return {
        "id": str(f.id),
        "table_id": str(f.table_id),
        "physical_name": f.physical_name,
        "display_name": f.display_name,
        "data_type": f.data_type,
        "nullable": f.nullable,
        "business_description": f.business_description,
        "is_query_allowed": f.is_query_allowed,
        "sensitive_risk_reason": f.sensitive_risk_reason,
        "status": f.status,
    }


def _serialize_term(t: SemanticTerm) -> Dict[str, Any]:
    return {
        "id": str(t.id),
        "dataset_id": str(t.dataset_id),
        "name": t.name,
        "aliases": t.aliases,
        "description": t.description,
        "target_type": t.target_type,
        "target_id": t.target_id,
        "status": t.status,
        "affected_reason": t.affected_reason,
        "revision": t.revision,
        "created_at": t.created_at.isoformat(),
        "updated_at": t.updated_at.isoformat(),
    }


def _serialize_metric(m: MetricDefinition) -> Dict[str, Any]:
    return {
        "id": str(m.id),
        "dataset_id": str(m.dataset_id),
        "name": m.name,
        "description": m.description,
        "table_id": str(m.table_id),
        "aggregation": m.aggregation,
        "field_id": str(m.field_id) if m.field_id else None,
        "filters": m.filters,
        "default_time_field_id": str(m.default_time_field_id) if m.default_time_field_id else None,
        "status": m.status,
        "affected_reason": m.affected_reason,
        "revision": m.revision,
        "created_at": m.created_at.isoformat(),
        "updated_at": m.updated_at.isoformat(),
    }


def _serialize_relation(r: TableRelation) -> Dict[str, Any]:
    return {
        "id": str(r.id),
        "dataset_id": str(r.dataset_id),
        "left_table_id": str(r.left_table_id),
        "right_table_id": str(r.right_table_id),
        "join_keys": r.join_keys,
        "cardinality": r.cardinality,
        "source": r.source,
        "risk_warning": r.risk_warning,
        "status": r.status,
        "affected_reason": r.affected_reason,
        "revision": r.revision,
        "created_at": r.created_at.isoformat(),
        "updated_at": r.updated_at.isoformat(),
    }


def _serialize_sql_example(e: SqlExample) -> Dict[str, Any]:
    return {
        "id": str(e.id),
        "dataset_id": str(e.dataset_id),
        "question": e.question,
        "sql_text": e.sql_text,
        "dialect": e.dialect,
        "business_note": e.business_note,
        "dependency_field_ids": e.dependency_field_ids,
        "human_confirmed": e.human_confirmed,
        "confirmed_at": e.confirmed_at.isoformat() if e.confirmed_at else None,
        "status": e.status,
        "affected_reason": e.affected_reason,
        "schema_revision": e.schema_revision,
        "semantic_revision": e.semantic_revision,
        "created_at": e.created_at.isoformat(),
        "updated_at": e.updated_at.isoformat(),
    }


def _bump_semantic_revision(dataset: Dataset) -> None:
    dataset.semantic_revision += 1
    dataset.updated_at = datetime.now(timezone.utc)


def get_semantics_overview(db: Session, owner_id: uuid.UUID, dataset_id: str) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    fields = db.scalars(
        select(DatasetField)
        .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
        .where(
            DatasetTable.dataset_id == dataset.id,
            DatasetTable.is_active.is_(True),
            DatasetField.is_active.is_(True),
        )
    ).all()
    terms = db.scalars(select(SemanticTerm).where(SemanticTerm.dataset_id == dataset.id)).all()
    metrics = db.scalars(
        select(MetricDefinition).where(MetricDefinition.dataset_id == dataset.id)
    ).all()
    relations = db.scalars(select(TableRelation).where(TableRelation.dataset_id == dataset.id)).all()
    examples = db.scalars(select(SqlExample).where(SqlExample.dataset_id == dataset.id)).all()

    return {
        "dataset_id": str(dataset.id),
        "schema_revision": dataset.schema_revision,
        "semantic_revision": dataset.semantic_revision,
        "metrics": {
            "total": len(metrics),
            "active": sum(1 for m in metrics if m.status == "ACTIVE"),
            "draft": sum(1 for m in metrics if m.status == "DRAFT"),
            "needs_revalidation": sum(1 for m in metrics if m.status == "NEEDS_REVALIDATION"),
        },
        "terms": {
            "total": len(terms),
            "active": sum(1 for t in terms if t.status == "ACTIVE"),
            "draft": sum(1 for t in terms if t.status == "DRAFT"),
            "needs_revalidation": sum(1 for t in terms if t.status == "NEEDS_REVALIDATION"),
        },
        "fields": {
            "total": len(fields),
            "allowed": sum(1 for f in fields if f.is_query_allowed),
            "forbidden": sum(1 for f in fields if not f.is_query_allowed),
            "active": sum(1 for f in fields if f.status == "ACTIVE"),
            "needs_revalidation": sum(1 for f in fields if f.status == "NEEDS_REVALIDATION"),
        },
        "relations": {
            "total": len(relations),
            "active": sum(1 for r in relations if r.status == "ACTIVE"),
            "pending": sum(1 for r in relations if r.status != "ACTIVE"),
            "needs_revalidation": sum(1 for r in relations if r.status == "NEEDS_REVALIDATION"),
        },
        "sql_examples": {
            "total": len(examples),
            "active_confirmed": sum(
                1 for e in examples if e.status == "ACTIVE" and e.human_confirmed
            ),
            "unconfirmed": sum(1 for e in examples if not e.human_confirmed),
        },
    }


def update_field(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    field_id: str,
    payload: FieldUpdateRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    fld = _get_dataset_field(db, dataset.id, field_id)

    if payload.display_name is not None:
        fld.display_name = payload.display_name.strip()
    if payload.business_description is not None:
        fld.business_description = payload.business_description.strip()
    if payload.is_query_allowed is not None:
        fld.is_query_allowed = payload.is_query_allowed
        if not payload.is_query_allowed:
            # Mark dependent active metrics as needs_revalidation when field becomes forbidden
            metrics = db.scalars(
                select(MetricDefinition).where(
                    MetricDefinition.dataset_id == dataset.id,
                    MetricDefinition.status == "ACTIVE",
                )
            ).all()
            for metric in metrics:
                filter_fids = {
                    str(flt.get("field_id"))
                    for flt in (metric.filters or [])
                    if isinstance(flt, dict)
                }
                if (
                    metric.field_id == fld.id
                    or metric.default_time_field_id == fld.id
                    or str(fld.id) in filter_fids
                ):
                    metric.status = "NEEDS_REVALIDATION"
                    metric.affected_reason = f"依赖字段 {fld.physical_name} 已被设为禁止问数"
    if payload.status is not None:
        fld.status = payload.status.value

    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(fld)
    return _serialize_field(fld)


def batch_confirm_low_risk_fields(
    db: Session,
    *,
    owner_id: uuid.UUID,
    dataset_id: str,
    payload: FieldBatchConfirmRequest,
) -> Dict[str, Any]:
    """Confirm only selected low-risk fields; skip sensitive or forbidden fields (AC-12)."""
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    confirmed_ids: List[str] = []
    skipped_sensitive_ids: List[str] = []

    for raw_fid in payload.field_ids:
        fld = _get_dataset_field(db, dataset.id, raw_fid)
        if fld.sensitive_risk_reason is not None or not fld.is_query_allowed:
            skipped_sensitive_ids.append(str(fld.id))
            continue
        fld.status = "ACTIVE"
        confirmed_ids.append(str(fld.id))

    if confirmed_ids:
        _bump_semantic_revision(dataset)
    db.commit()
    return {
        "confirmed_count": len(confirmed_ids),
        "confirmed_ids": confirmed_ids,
        "skipped_sensitive_ids": skipped_sensitive_ids,
    }


def list_terms(db: Session, owner_id: uuid.UUID, dataset_id: str) -> List[Dict[str, Any]]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(SemanticTerm)
        .where(SemanticTerm.dataset_id == dataset.id)
        .order_by(SemanticTerm.created_at)
    ).all()
    return [_serialize_term(r) for r in rows]


def create_term(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: TermUpsertRequest
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    term = SemanticTerm(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        name=payload.name.strip(),
        aliases=[a.strip() for a in payload.aliases if a.strip()],
        description=payload.description.strip(),
        target_type=payload.target_type,
        target_id=payload.target_id,
        status=payload.status.value,
        revision=dataset.semantic_revision,
    )
    db.add(term)
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(term)
    return _serialize_term(term)


def update_term(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    term_id: str,
    payload: TermPatchRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    tid = parse_uuid(term_id, ErrorCode.NOT_FOUND, "术语不存在。")
    term = db.scalar(
        select(SemanticTerm).where(SemanticTerm.id == tid, SemanticTerm.dataset_id == dataset.id)
    )
    if term is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="术语不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if payload.name is not None:
        term.name = payload.name.strip()
    if payload.aliases is not None:
        term.aliases = [a.strip() for a in payload.aliases if a.strip()]
    if payload.description is not None:
        term.description = payload.description.strip()
    if payload.target_type is not None:
        term.target_type = payload.target_type
    if payload.target_id is not None:
        term.target_id = payload.target_id
    if payload.status is not None:
        term.status = payload.status.value
        if payload.status.value == "ACTIVE":
            term.affected_reason = None
    term.revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(term)
    return _serialize_term(term)


def delete_term(db: Session, owner_id: uuid.UUID, dataset_id: str, term_id: str) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    tid = parse_uuid(term_id, ErrorCode.NOT_FOUND, "术语不存在。")
    term = db.scalar(
        select(SemanticTerm).where(SemanticTerm.id == tid, SemanticTerm.dataset_id == dataset.id)
    )
    if term is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="术语不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    db.delete(term)
    _bump_semantic_revision(dataset)
    db.commit()
    return {"deleted": True, "term_id": term_id}


def _validate_metric_references(
    db: Session,
    dataset_id: uuid.UUID,
    *,
    table_id_str: str,
    field_id_str: Optional[str],
    time_field_id_str: Optional[str],
    filters: List[Dict[str, Any]],
    target_status: str,
) -> tuple[uuid.UUID, Optional[uuid.UUID], Optional[uuid.UUID]]:
    tbl = _get_dataset_table(db, dataset_id, table_id_str)
    referenced_fields: List[DatasetField] = []

    resolved_field_id: Optional[uuid.UUID] = None
    if field_id_str:
        fld = _get_dataset_field(db, dataset_id, field_id_str, expected_table_id=tbl.id)
        resolved_field_id = fld.id
        referenced_fields.append(fld)

    resolved_time_id: Optional[uuid.UUID] = None
    if time_field_id_str:
        tfld = _get_dataset_field(db, dataset_id, time_field_id_str, expected_table_id=tbl.id)
        resolved_time_id = tfld.id
        referenced_fields.append(tfld)

    for flt in filters:
        ffld = _get_dataset_field(db, dataset_id, str(flt["field_id"]), expected_table_id=tbl.id)
        referenced_fields.append(ffld)

    if target_status == "ACTIVE":
        for rf in referenced_fields:
            if not rf.is_query_allowed:
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    message=f"指标引用了禁止问数字段「{rf.physical_name}」，无法启用（AC-16）。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

    return tbl.id, resolved_field_id, resolved_time_id


def list_metrics(db: Session, owner_id: uuid.UUID, dataset_id: str) -> List[Dict[str, Any]]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(MetricDefinition)
        .where(MetricDefinition.dataset_id == dataset.id)
        .order_by(MetricDefinition.created_at)
    ).all()
    return [_serialize_metric(r) for r in rows]


def create_metric(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: MetricUpsertRequest
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    filters_dicts = [f.model_dump() for f in payload.filters]
    tbl_id, fld_id, time_id = _validate_metric_references(
        db,
        dataset.id,
        table_id_str=payload.table_id,
        field_id_str=payload.field_id,
        time_field_id_str=payload.default_time_field_id,
        filters=filters_dicts,
        target_status=payload.status.value,
    )
    metric = MetricDefinition(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        table_id=tbl_id,
        aggregation=payload.aggregation.value,
        field_id=fld_id,
        filters=filters_dicts,
        default_time_field_id=time_id,
        status=payload.status.value,
        revision=dataset.semantic_revision,
    )
    db.add(metric)
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(metric)
    return _serialize_metric(metric)


def update_metric(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    metric_id: str,
    payload: MetricPatchRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    mid = parse_uuid(metric_id, ErrorCode.NOT_FOUND, "指标不存在。")
    metric = db.scalar(
        select(MetricDefinition).where(
            MetricDefinition.id == mid, MetricDefinition.dataset_id == dataset.id
        )
    )
    if metric is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="指标不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    next_table = payload.table_id if payload.table_id is not None else str(metric.table_id)
    next_field = (
        payload.field_id
        if payload.field_id is not None
        else (str(metric.field_id) if metric.field_id else None)
    )
    next_time = (
        payload.default_time_field_id
        if payload.default_time_field_id is not None
        else (str(metric.default_time_field_id) if metric.default_time_field_id else None)
    )
    next_filters = (
        [f.model_dump() for f in payload.filters]
        if payload.filters is not None
        else list(metric.filters or [])
    )
    next_status = payload.status.value if payload.status is not None else metric.status

    tbl_id, fld_id, time_id = _validate_metric_references(
        db,
        dataset.id,
        table_id_str=next_table,
        field_id_str=next_field,
        time_field_id_str=next_time,
        filters=next_filters,
        target_status=next_status,
    )

    if payload.name is not None:
        metric.name = payload.name.strip()
    if payload.description is not None:
        metric.description = payload.description.strip()
    if payload.aggregation is not None:
        metric.aggregation = payload.aggregation.value
    metric.table_id = tbl_id
    metric.field_id = fld_id
    metric.default_time_field_id = time_id
    metric.filters = next_filters
    metric.status = next_status
    if next_status == "ACTIVE":
        metric.affected_reason = None
    metric.revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(metric)
    return _serialize_metric(metric)


def delete_metric(db: Session, owner_id: uuid.UUID, dataset_id: str, metric_id: str) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    mid = parse_uuid(metric_id, ErrorCode.NOT_FOUND, "指标不存在。")
    metric = db.scalar(
        select(MetricDefinition).where(
            MetricDefinition.id == mid, MetricDefinition.dataset_id == dataset.id
        )
    )
    if metric is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="指标不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    db.delete(metric)
    _bump_semantic_revision(dataset)
    db.commit()
    return {"deleted": True, "metric_id": metric_id}


def list_relations(db: Session, owner_id: uuid.UUID, dataset_id: str) -> List[Dict[str, Any]]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(TableRelation)
        .where(TableRelation.dataset_id == dataset.id)
        .order_by(TableRelation.created_at)
    ).all()
    return [_serialize_relation(r) for r in rows]


def _default_cardinality_warning(cardinality: str) -> Optional[str]:
    if cardinality in {"1:N", "N:M"}:
        return "存在一对多/多对多扇出风险，聚合时需注意防重复计数。"
    return None


def create_relation(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: RelationUpsertRequest
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    left_tbl = _get_dataset_table(db, dataset.id, payload.left_table_id)
    right_tbl = _get_dataset_table(db, dataset.id, payload.right_table_id)
    validated_keys: List[Dict[str, str]] = []
    for pair in payload.join_keys:
        lf = _get_dataset_field(db, dataset.id, pair.left_field_id, expected_table_id=left_tbl.id)
        rf = _get_dataset_field(db, dataset.id, pair.right_field_id, expected_table_id=right_tbl.id)
        validated_keys.append({"left_field_id": str(lf.id), "right_field_id": str(rf.id)})

    rel = TableRelation(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        left_table_id=left_tbl.id,
        right_table_id=right_tbl.id,
        join_keys=validated_keys,
        cardinality=payload.cardinality.value,
        source=payload.source.value,
        risk_warning=payload.risk_warning or _default_cardinality_warning(payload.cardinality.value),
        status=payload.status.value,
        revision=dataset.semantic_revision,
    )
    db.add(rel)
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(rel)
    return _serialize_relation(rel)


def update_relation(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    relation_id: str,
    payload: RelationPatchRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rid = parse_uuid(relation_id, ErrorCode.NOT_FOUND, "表关联不存在。")
    rel = db.scalar(
        select(TableRelation).where(TableRelation.id == rid, TableRelation.dataset_id == dataset.id)
    )
    if rel is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="表关联不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    if payload.join_keys is not None:
        validated_keys: List[Dict[str, str]] = []
        for pair in payload.join_keys:
            lf = _get_dataset_field(
                db, dataset.id, pair.left_field_id, expected_table_id=rel.left_table_id
            )
            rf = _get_dataset_field(
                db, dataset.id, pair.right_field_id, expected_table_id=rel.right_table_id
            )
            validated_keys.append({"left_field_id": str(lf.id), "right_field_id": str(rf.id)})
        rel.join_keys = validated_keys
    if payload.cardinality is not None:
        rel.cardinality = payload.cardinality.value
    if payload.risk_warning is not None:
        rel.risk_warning = payload.risk_warning
    if payload.status is not None:
        rel.status = payload.status.value
        if payload.status.value == "ACTIVE":
            rel.affected_reason = None
    rel.revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(rel)
    return _serialize_relation(rel)


def delete_relation(
    db: Session, owner_id: uuid.UUID, dataset_id: str, relation_id: str
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rid = parse_uuid(relation_id, ErrorCode.NOT_FOUND, "表关联不存在。")
    rel = db.scalar(
        select(TableRelation).where(TableRelation.id == rid, TableRelation.dataset_id == dataset.id)
    )
    if rel is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="表关联不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    db.delete(rel)
    _bump_semantic_revision(dataset)
    db.commit()
    return {"deleted": True, "relation_id": relation_id}


def list_sql_examples(db: Session, owner_id: uuid.UUID, dataset_id: str) -> List[Dict[str, Any]]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(SqlExample)
        .where(SqlExample.dataset_id == dataset.id)
        .order_by(SqlExample.created_at)
    ).all()
    return [_serialize_sql_example(r) for r in rows]


def create_sql_example(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: SqlExampleUpsertRequest
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    _validate_readonly_example_sql(payload.sql_text, payload.dialect.value)

    if payload.status.value == "ACTIVE" and not payload.human_confirmed:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="精选 SQL 示例必须经人工确认（human_confirmed=true）才可启用（P-06 / AC-55）。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    dep_ids = [str(_get_dataset_field(db, dataset.id, fid).id) for fid in payload.dependency_field_ids]
    now = datetime.now(timezone.utc)
    example = SqlExample(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        question=payload.question.strip(),
        sql_text=payload.sql_text.strip(),
        dialect=payload.dialect.value,
        business_note=payload.business_note.strip(),
        dependency_field_ids=dep_ids,
        human_confirmed=payload.human_confirmed,
        confirmed_at=now if payload.human_confirmed else None,
        status=payload.status.value,
        schema_revision=dataset.schema_revision,
        semantic_revision=dataset.semantic_revision,
    )
    db.add(example)
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(example)
    return _serialize_sql_example(example)


def update_sql_example(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    example_id: str,
    payload: SqlExamplePatchRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    eid = parse_uuid(example_id, ErrorCode.NOT_FOUND, "SQL 示例不存在。")
    ex = db.scalar(
        select(SqlExample).where(SqlExample.id == eid, SqlExample.dataset_id == dataset.id)
    )
    if ex is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="SQL 示例不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    next_sql = payload.sql_text if payload.sql_text is not None else ex.sql_text
    next_dialect = payload.dialect.value if payload.dialect is not None else ex.dialect
    if payload.sql_text is not None or payload.dialect is not None:
        _validate_readonly_example_sql(next_sql, next_dialect)

    next_confirmed = (
        payload.human_confirmed if payload.human_confirmed is not None else ex.human_confirmed
    )
    next_status = payload.status.value if payload.status is not None else ex.status
    if next_status == "ACTIVE" and not next_confirmed:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="精选 SQL 示例必须经人工确认（human_confirmed=true）才可启用（P-06 / AC-55）。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    if payload.question is not None:
        ex.question = payload.question.strip()
    ex.sql_text = next_sql.strip()
    ex.dialect = next_dialect
    if payload.business_note is not None:
        ex.business_note = payload.business_note.strip()
    if payload.dependency_field_ids is not None:
        ex.dependency_field_ids = [
            str(_get_dataset_field(db, dataset.id, fid).id)
            for fid in payload.dependency_field_ids
        ]
    if payload.human_confirmed is not None:
        ex.human_confirmed = payload.human_confirmed
        ex.confirmed_at = datetime.now(timezone.utc) if payload.human_confirmed else None
    ex.status = next_status
    if next_status == "ACTIVE":
        ex.affected_reason = None
    ex.semantic_revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(ex)
    return _serialize_sql_example(ex)


def delete_sql_example(
    db: Session, owner_id: uuid.UUID, dataset_id: str, example_id: str
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    eid = parse_uuid(example_id, ErrorCode.NOT_FOUND, "SQL 示例不存在。")
    ex = db.scalar(
        select(SqlExample).where(SqlExample.id == eid, SqlExample.dataset_id == dataset.id)
    )
    if ex is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="SQL 示例不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    db.delete(ex)
    _bump_semantic_revision(dataset)
    db.commit()
    return {"deleted": True, "example_id": example_id}


def get_trusted_semantic_context(db: Session, dataset_id: uuid.UUID) -> Dict[str, Any]:
    """Return ONLY active, authorized, human-approved semantic assets for query planning (AC-13/15/16/36/55)."""
    tables = db.scalars(
        select(DatasetTable).where(
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
        )
    ).all()
    allowed_fields = db.scalars(
        select(DatasetField)
        .join(DatasetTable, DatasetField.table_id == DatasetTable.id)
        .where(
            DatasetTable.dataset_id == dataset_id,
            DatasetTable.is_active.is_(True),
            DatasetField.is_active.is_(True),
            DatasetField.is_query_allowed.is_(True),
        )
    ).all()
    terms = db.scalars(
        select(SemanticTerm).where(
            SemanticTerm.dataset_id == dataset_id,
            SemanticTerm.status == "ACTIVE",
        )
    ).all()
    metrics = db.scalars(
        select(MetricDefinition).where(
            MetricDefinition.dataset_id == dataset_id,
            MetricDefinition.status == "ACTIVE",
        )
    ).all()
    relations = db.scalars(
        select(TableRelation).where(
            TableRelation.dataset_id == dataset_id,
            TableRelation.status == "ACTIVE",
        )
    ).all()
    examples = db.scalars(
        select(SqlExample).where(
            SqlExample.dataset_id == dataset_id,
            SqlExample.status == "ACTIVE",
            SqlExample.human_confirmed.is_(True),
        )
    ).all()

    return {
        "tables": [{"id": str(t.id), "physical_name": t.physical_name, "display_name": t.display_name} for t in tables],
        "fields": [_serialize_field(f) for f in allowed_fields],
        "terms": [_serialize_term(t) for t in terms],
        "metrics": [_serialize_metric(m) for m in metrics],
        "relations": [_serialize_relation(r) for r in relations],
        "sql_examples": [_serialize_sql_example(e) for e in examples],
    }

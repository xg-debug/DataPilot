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
from app.modules.query.attribution.formula import (
    draft_metric_formula_heuristic,
    extract_decomposition_field_ids,
    validate_metric_decomposition,
)
from app.modules.semantics.models import (
    MetricDefinition,
    SemanticRule,
    SemanticTerm,
    SqlExample,
    TableRelation,
)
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
        "formula_type": getattr(m, "formula_type", "SIMPLE"),
        "decomposition": getattr(m, "decomposition_json", None),
        "attribution_dimensions": list(getattr(m, "attribution_dimensions_json", None) or []),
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
        "source": getattr(e, "source", "MANUAL"),
        "source_turn_id": str(e.source_turn_id) if getattr(e, "source_turn_id", None) else None,
        "human_confirmed": e.human_confirmed,
        "confirmed_at": e.confirmed_at.isoformat() if e.confirmed_at else None,
        "status": e.status,
        "affected_reason": e.affected_reason,
        "schema_revision": e.schema_revision,
        "semantic_revision": e.semantic_revision,
        "created_at": e.created_at.isoformat(),
        "updated_at": e.updated_at.isoformat(),
    }


def _serialize_rule(r: SemanticRule) -> Dict[str, Any]:
    return {
        "id": str(r.id),
        "dataset_id": str(r.dataset_id),
        "table_id": str(r.table_id),
        "name": r.name,
        "description": r.description,
        "filter_spec": r.filter_spec_json,
        "status": r.status,
        "affected_reason": r.affected_reason,
        "revision": r.revision,
        "created_at": r.created_at.isoformat(),
        "updated_at": r.updated_at.isoformat(),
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
    rules = db.scalars(select(SemanticRule).where(SemanticRule.dataset_id == dataset.id)).all()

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
        "rules": {
            "total": len(rules),
            "active": sum(1 for r in rules if r.status == "ACTIVE"),
            "draft": sum(1 for r in rules if r.status == "DRAFT"),
            "needs_revalidation": sum(1 for r in rules if r.status == "NEEDS_REVALIDATION"),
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
            "staging": sum(
                1
                for e in examples
                if getattr(e, "source", "MANUAL") == "STAGING_FROM_TURN" and e.status == "DRAFT"
            ),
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
                decomp_fids = extract_decomposition_field_ids(
                    getattr(metric, "decomposition_json", None),
                    getattr(metric, "attribution_dimensions_json", None),
                )
                if (
                    metric.field_id == fld.id
                    or metric.default_time_field_id == fld.id
                    or str(fld.id) in filter_fids
                    or str(fld.id) in decomp_fids
                ):
                    metric.status = "NEEDS_REVALIDATION"
                    metric.affected_reason = f"依赖字段 {fld.physical_name} 已被设为禁止问数"

            # Mark dependent active table rules as needs_revalidation when field becomes forbidden (AC-62)
            rules = db.scalars(
                select(SemanticRule).where(
                    SemanticRule.dataset_id == dataset.id,
                    SemanticRule.status == "ACTIVE",
                )
            ).all()
            for rule in rules:
                rule_fids = {
                    str(flt.get("field_id"))
                    for flt in (rule.filter_spec_json or [])
                    if isinstance(flt, dict)
                }
                if str(fld.id) in rule_fids:
                    rule.status = "NEEDS_REVALIDATION"
                    rule.affected_reason = f"依赖字段 {fld.physical_name} 已被设为禁止问数"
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
    table_fields = db.scalars(
        select(DatasetField).where(
            DatasetField.table_id == tbl_id,
            DatasetField.is_active.is_(True),
        )
    ).all()
    table_fields_by_id = {str(f.id): f for f in table_fields}
    validated_decomp, validated_dims = validate_metric_decomposition(
        formula_type=payload.formula_type.value,
        metric_field_id=str(fld_id) if fld_id else None,
        decomposition=payload.decomposition,
        attribution_dimensions=payload.attribution_dimensions,
        table_fields_by_id=table_fields_by_id,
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
        formula_type=payload.formula_type.value,
        decomposition_json=validated_decomp,
        attribution_dimensions_json=validated_dims,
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
    next_formula_type = (
        payload.formula_type.value
        if payload.formula_type is not None
        else getattr(metric, "formula_type", "SIMPLE")
    )
    next_decomp = (
        payload.decomposition
        if payload.decomposition is not None
        else getattr(metric, "decomposition_json", None)
    )
    next_dims = (
        payload.attribution_dimensions
        if payload.attribution_dimensions is not None
        else list(getattr(metric, "attribution_dimensions_json", None) or [])
    )

    tbl_id, fld_id, time_id = _validate_metric_references(
        db,
        dataset.id,
        table_id_str=next_table,
        field_id_str=next_field,
        time_field_id_str=next_time,
        filters=next_filters,
        target_status=next_status,
    )
    table_fields = db.scalars(
        select(DatasetField).where(
            DatasetField.table_id == tbl_id,
            DatasetField.is_active.is_(True),
        )
    ).all()
    table_fields_by_id = {str(f.id): f for f in table_fields}
    validated_decomp, validated_dims = validate_metric_decomposition(
        formula_type=next_formula_type,
        metric_field_id=str(fld_id) if fld_id else None,
        decomposition=next_decomp,
        attribution_dimensions=next_dims,
        table_fields_by_id=table_fields_by_id,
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
    metric.formula_type = next_formula_type
    metric.decomposition_json = validated_decomp
    metric.attribution_dimensions_json = validated_dims
    metric.status = next_status
    if next_status == "ACTIVE":
        metric.affected_reason = None
    metric.revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(metric)
    return _serialize_metric(metric)


def draft_metric_formula(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: MetricFormulaDraftRequest
) -> Dict[str, Any]:
    """Generate a DRAFT declarative metric decomposition & orthogonal dimensions for review (AC-64)."""
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    tbl = _get_dataset_table(db, dataset.id, payload.table_id)
    fields = db.scalars(
        select(DatasetField).where(
            DatasetField.table_id == tbl.id,
            DatasetField.is_active.is_(True),
        )
    ).all()
    serialized = [_serialize_field(f) for f in fields]
    return draft_metric_formula_heuristic(
        table_id=str(tbl.id),
        table_fields=serialized,
        metric_name=payload.metric_name.strip(),
        total_field_id=payload.total_field_id,
    )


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


def _sync_embeddings_safe(db: Session, *, owner_id: uuid.UUID, dataset_id: uuid.UUID) -> Dict[str, Any]:
    from app.modules.query.retrieval.hybrid_search import sync_dataset_embeddings

    summary = sync_dataset_embeddings(db, owner_id=owner_id, dataset_id=dataset_id)
    db.commit()
    return summary


def stage_sql_example_from_turn(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    payload: StageSqlFromTurnRequest,
) -> Dict[str, Any]:
    """Send a succeeded turn's SQL to DRAFT Staging queue without auto-activating (D-15 / AC-63)."""
    from app.modules.query.models import QueryAttempt, QueryExecution, QueryTurn

    dataset = get_owned_dataset(db, owner_id, dataset_id)
    tid = parse_uuid(payload.turn_id, ErrorCode.NOT_FOUND, "查询轮次不存在。")
    turn = db.scalar(
        select(QueryTurn).where(
            QueryTurn.id == tid,
            QueryTurn.owner_id == owner_id,
            QueryTurn.dataset_id == dataset.id,
        )
    )
    if turn is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="查询轮次不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    exec_row = db.scalar(
        select(QueryExecution)
        .join(QueryAttempt, QueryExecution.attempt_id == QueryAttempt.id)
        .where(
            QueryAttempt.turn_id == turn.id,
            QueryExecution.status == "SUCCEEDED",
        )
        .order_by(QueryExecution.created_at.desc())
    )
    if exec_row is None or not exec_row.sql_redacted.strip():
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="仅成功执行并生成有效 SQL 的轮次可进入待审核示例队列。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    dialect = "mysql" if dataset.source_type == "MYSQL" else "postgresql"
    _validate_readonly_example_sql(exec_row.sql_redacted, dialect)

    example = SqlExample(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        question=turn.question.strip(),
        sql_text=exec_row.sql_redacted.strip(),
        dialect=dialect,
        business_note=payload.business_note.strip(),
        dependency_field_ids=[],
        source="STAGING_FROM_TURN",
        source_turn_id=turn.id,
        human_confirmed=False,
        confirmed_at=None,
        status="DRAFT",
        schema_revision=dataset.schema_revision,
        semantic_revision=dataset.semantic_revision,
    )
    db.add(example)
    db.commit()
    db.refresh(example)
    return _serialize_sql_example(example)


def confirm_sql_example(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    example_id: str,
    payload: Optional[SqlExampleConfirmRequest] = None,
) -> Dict[str, Any]:
    """Explicitly confirm and activate a DRAFT/Staging SQL example and refresh embeddings (AC-63)."""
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

    _validate_readonly_example_sql(ex.sql_text, ex.dialect)
    for fid in ex.dependency_field_ids or []:
        fld = _get_dataset_field(db, dataset.id, str(fid))
        if not fld.is_query_allowed:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                message=f"示例依赖禁止问数字段「{fld.physical_name}」，无法启用。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

    if payload is not None:
        if payload.question is not None:
            ex.question = payload.question.strip()
        if payload.business_note is not None:
            ex.business_note = payload.business_note.strip()

    ex.human_confirmed = True
    ex.confirmed_at = datetime.now(timezone.utc)
    ex.status = "ACTIVE"
    ex.affected_reason = None
    ex.semantic_revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(ex)
    _sync_embeddings_safe(db, owner_id=owner_id, dataset_id=dataset.id)
    return _serialize_sql_example(ex)


def _validate_rule_filters(
    db: Session,
    *,
    dataset_id: uuid.UUID,
    table_id_str: str,
    filter_spec: List[Dict[str, Any]],
    target_status: str,
) -> uuid.UUID:
    tbl = _get_dataset_table(db, dataset_id, table_id_str)
    if not filter_spec:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="表级口径规则至少需要一条结构化过滤条件。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    for flt in filter_spec:
        fld = _get_dataset_field(db, dataset_id, str(flt["field_id"]), expected_table_id=tbl.id)
        if target_status == "ACTIVE" and not fld.is_query_allowed:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                message=f"规则引用了禁止问数字段「{fld.physical_name}」，无法启用（AC-62）。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
    return tbl.id


def list_rules(db: Session, owner_id: uuid.UUID, dataset_id: str) -> List[Dict[str, Any]]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rows = db.scalars(
        select(SemanticRule)
        .where(SemanticRule.dataset_id == dataset.id)
        .order_by(SemanticRule.created_at)
    ).all()
    return [_serialize_rule(r) for r in rows]


def create_rule(
    db: Session, owner_id: uuid.UUID, dataset_id: str, payload: RuleUpsertRequest
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    filters_dicts = [f.model_dump() for f in payload.filter_spec]
    tbl_id = _validate_rule_filters(
        db,
        dataset_id=dataset.id,
        table_id_str=payload.table_id,
        filter_spec=filters_dicts,
        target_status=payload.status.value,
    )
    rule = SemanticRule(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        table_id=tbl_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        filter_spec_json=filters_dicts,
        status=payload.status.value,
        revision=dataset.semantic_revision,
    )
    db.add(rule)
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(rule)
    if rule.status == "ACTIVE":
        _sync_embeddings_safe(db, owner_id=owner_id, dataset_id=dataset.id)
    return _serialize_rule(rule)


def update_rule(
    db: Session,
    owner_id: uuid.UUID,
    dataset_id: str,
    rule_id: str,
    payload: RulePatchRequest,
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rid = parse_uuid(rule_id, ErrorCode.NOT_FOUND, "表级口径规则不存在。")
    rule = db.scalar(
        select(SemanticRule).where(SemanticRule.id == rid, SemanticRule.dataset_id == dataset.id)
    )
    if rule is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="表级口径规则不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    next_filters = (
        [f.model_dump() for f in payload.filter_spec]
        if payload.filter_spec is not None
        else list(rule.filter_spec_json or [])
    )
    next_status = payload.status.value if payload.status is not None else rule.status
    _validate_rule_filters(
        db,
        dataset_id=dataset.id,
        table_id_str=str(rule.table_id),
        filter_spec=next_filters,
        target_status=next_status,
    )

    if payload.name is not None:
        rule.name = payload.name.strip()
    if payload.description is not None:
        rule.description = payload.description.strip()
    rule.filter_spec_json = next_filters
    rule.status = next_status
    if next_status == "ACTIVE":
        rule.affected_reason = None
    rule.revision = dataset.semantic_revision
    _bump_semantic_revision(dataset)
    db.commit()
    db.refresh(rule)
    _sync_embeddings_safe(db, owner_id=owner_id, dataset_id=dataset.id)
    return _serialize_rule(rule)


def delete_rule(db: Session, owner_id: uuid.UUID, dataset_id: str, rule_id: str) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    rid = parse_uuid(rule_id, ErrorCode.NOT_FOUND, "表级口径规则不存在。")
    rule = db.scalar(
        select(SemanticRule).where(SemanticRule.id == rid, SemanticRule.dataset_id == dataset.id)
    )
    if rule is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="表级口径规则不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    db.delete(rule)
    _bump_semantic_revision(dataset)
    db.commit()
    _sync_embeddings_safe(db, owner_id=owner_id, dataset_id=dataset.id)
    return {"deleted": True, "rule_id": rule_id}


def sync_embeddings_for_dataset(
    db: Session, owner_id: uuid.UUID, dataset_id: str
) -> Dict[str, Any]:
    dataset = get_owned_dataset(db, owner_id, dataset_id)
    return _sync_embeddings_safe(db, owner_id=owner_id, dataset_id=dataset.id)


def get_trusted_semantic_context(db: Session, dataset_id: uuid.UUID) -> Dict[str, Any]:
    """Return ONLY active, authorized, human-approved semantic assets for query planning (AC-13/15/16/36/55/62)."""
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
    rules = db.scalars(
        select(SemanticRule).where(
            SemanticRule.dataset_id == dataset_id,
            SemanticRule.status == "ACTIVE",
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
        "rules": [_serialize_rule(r) for r in rules],
        "relations": [_serialize_relation(r) for r in relations],
        "sql_examples": [_serialize_sql_example(e) for e in examples],
    }

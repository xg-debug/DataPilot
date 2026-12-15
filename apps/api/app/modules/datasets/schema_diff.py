from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.datasets.models import Dataset, DatasetField, DatasetTable
from app.modules.query.attribution.formula import extract_decomposition_field_ids
from app.modules.semantics.models import (
    MetricDefinition,
    SemanticRule,
    SemanticTerm,
    SqlExample,
    TableRelation,
)


@dataclass(frozen=True)
class SchemaFieldSpec:
    physical_name: str
    display_name: str
    data_type: str
    nullable: bool = True
    comment: str = ""
    sensitive_risk_reason: Optional[str] = None
    profile: Optional[dict] = None


@dataclass(frozen=True)
class SchemaTableSpec:
    logical_name: str
    physical_schema: str
    physical_name: str
    display_name: str
    object_type: Literal["SHEET", "TABLE", "VIEW"]
    row_estimate: int
    comment: str
    fields: Sequence[SchemaFieldSpec]


def apply_schema_sync_and_invalidate(
    db: Session,
    dataset: Dataset,
    table_specs: Sequence[SchemaTableSpec],
    *,
    version_id: Optional[uuid.UUID] = None,
    active_revision: int = 1,
    append_only: bool = False,
) -> Dict[str, Any]:
    """Synchronize DatasetTable/DatasetField metadata and selectively invalidate affected semantics (D-07)."""
    existing_tables = list(
        db.scalars(
            select(DatasetTable).where(
                DatasetTable.dataset_id == dataset.id,
                DatasetTable.is_active.is_(True),
            )
        ).all()
    )
    existing_by_logical: Dict[str, DatasetTable] = {
        tbl.logical_name: tbl for tbl in existing_tables
    }
    incoming_by_logical: Dict[str, SchemaTableSpec] = {
        spec.logical_name: spec for spec in table_specs
    }

    added_tables: List[str] = []
    removed_tables: List[str] = []
    added_fields: List[str] = []
    removed_fields: List[str] = []
    changed_type_fields: List[str] = []

    removed_table_ids: Set[uuid.UUID] = set()
    removed_field_ids: Set[uuid.UUID] = set()
    changed_field_ids: Set[uuid.UUID] = set()

    # 1. Handle removed tables
    for logical_name, old_tbl in existing_by_logical.items():
        if append_only or logical_name in incoming_by_logical:
            continue
        old_tbl.is_active = False
        removed_tables.append(old_tbl.display_name)
        removed_table_ids.add(old_tbl.id)
        old_fields = db.scalars(
            select(DatasetField).where(
                DatasetField.table_id == old_tbl.id,
                DatasetField.is_active.is_(True),
            )
        ).all()
        for fld in old_fields:
            fld.is_active = False
            removed_fields.append(f"{old_tbl.display_name}.{fld.physical_name}")
            removed_field_ids.add(fld.id)

    # 2. Handle kept/updated tables and newly added tables
    for spec in table_specs:
        existing_tbl = existing_by_logical.get(spec.logical_name)
        if existing_tbl is None:
            new_tbl = DatasetTable(
                id=uuid.uuid4(),
                dataset_id=dataset.id,
                version_id=version_id,
                physical_schema=spec.physical_schema,
                physical_name=spec.physical_name,
                logical_name=spec.logical_name,
                display_name=spec.display_name,
                object_type=spec.object_type,
                row_estimate=spec.row_estimate,
                comment=spec.comment,
                active_revision=active_revision,
                is_active=True,
            )
            db.add(new_tbl)
            db.flush()
            added_tables.append(spec.display_name)
            for fspec in spec.fields:
                db.add(
                    DatasetField(
                        id=uuid.uuid4(),
                        table_id=new_tbl.id,
                        metadata_json=fspec.profile,
                        physical_name=fspec.physical_name,
                        display_name=fspec.display_name,
                        data_type=fspec.data_type,
                        nullable=fspec.nullable,
                        comment=fspec.comment,
                        sensitive_risk_reason=fspec.sensitive_risk_reason,
                        status="DRAFT",
                        is_query_allowed=True,
                        is_active=True,
                    )
                )
                added_fields.append(f"{spec.display_name}.{fspec.physical_name}")
            continue

        if append_only:
            continue

        # Update existing table pointer/row estimate without changing its UUID (AC-09)
        existing_tbl.version_id = version_id
        existing_tbl.physical_schema = spec.physical_schema
        existing_tbl.physical_name = spec.physical_name
        existing_tbl.object_type = spec.object_type
        existing_tbl.row_estimate = spec.row_estimate
        existing_tbl.comment = spec.comment
        existing_tbl.active_revision = active_revision

        old_fields_list = list(
            db.scalars(
                select(DatasetField).where(
                    DatasetField.table_id == existing_tbl.id,
                    DatasetField.is_active.is_(True),
                )
            ).all()
        )
        old_fields_by_name = {f.physical_name: f for f in old_fields_list}
        incoming_fields_by_name = {f.physical_name: f for f in spec.fields}

        for fname, old_f in old_fields_by_name.items():
            if fname not in incoming_fields_by_name:
                old_f.is_active = False
                removed_fields.append(f"{existing_tbl.display_name}.{fname}")
                removed_field_ids.add(old_f.id)

        for fspec in spec.fields:
            old_f = old_fields_by_name.get(fspec.physical_name)
            if old_f is None:
                db.add(
                    DatasetField(
                        id=uuid.uuid4(),
                        table_id=existing_tbl.id,
                        metadata_json=fspec.profile,
                        physical_name=fspec.physical_name,
                        display_name=fspec.display_name,
                        data_type=fspec.data_type,
                        nullable=fspec.nullable,
                        comment=fspec.comment,
                        sensitive_risk_reason=fspec.sensitive_risk_reason,
                        status="DRAFT",
                        is_query_allowed=True,
                        is_active=True,
                    )
                )
                added_fields.append(f"{existing_tbl.display_name}.{fspec.physical_name}")
            else:
                old_f.nullable = fspec.nullable
                old_f.metadata_json = fspec.profile
                old_f.comment = fspec.comment
                if old_f.data_type != fspec.data_type:
                    old_type = old_f.data_type
                    old_f.data_type = fspec.data_type
                    changed_type_fields.append(
                        f"{existing_tbl.display_name}.{fspec.physical_name} ({old_type} -> {fspec.data_type})"
                    )
                    changed_field_ids.add(old_f.id)
                    if old_f.status == "ACTIVE":
                        old_f.status = "NEEDS_REVALIDATION"

    # 3. Selectively invalidate dependent semantic assets only (D-07 / AC-10)
    affected_field_ids = removed_field_ids | changed_field_ids
    affected_field_id_strs = {str(fid) for fid in affected_field_ids}
    affected_table_id_strs = {str(tid) for tid in removed_table_ids}

    invalidated_metrics: List[str] = []
    invalidated_metric_ids: Set[str] = set()
    invalidated_relations: List[str] = []
    invalidated_terms: List[str] = []
    invalidated_examples: List[str] = []
    invalidated_rules: List[str] = []

    if affected_field_ids or removed_table_ids:
        metrics = db.scalars(
            select(MetricDefinition).where(
                MetricDefinition.dataset_id == dataset.id,
                MetricDefinition.status == "ACTIVE",
            )
        ).all()
        for metric in metrics:
            filter_field_ids = {
                str(flt.get("field_id"))
                for flt in (metric.filters or [])
                if isinstance(flt, dict) and flt.get("field_id")
            }
            decomp_field_ids = extract_decomposition_field_ids(
                getattr(metric, "decomposition_json", None),
                getattr(metric, "attribution_dimensions_json", None),
            )
            is_affected = (
                metric.table_id in removed_table_ids
                or (metric.field_id is not None and metric.field_id in affected_field_ids)
                or (
                    metric.default_time_field_id is not None
                    and metric.default_time_field_id in affected_field_ids
                )
                or bool((filter_field_ids | decomp_field_ids) & affected_field_id_strs)
            )
            if is_affected:
                metric.status = "NEEDS_REVALIDATION"
                metric.affected_reason = "依赖的表或字段在最新 Schema 变更中被删除或类型变更"
                invalidated_metrics.append(metric.name)
                invalidated_metric_ids.add(str(metric.id))

        relations = db.scalars(
            select(TableRelation).where(
                TableRelation.dataset_id == dataset.id,
                TableRelation.status == "ACTIVE",
            )
        ).all()
        for rel in relations:
            key_field_ids: Set[str] = set()
            for pair in rel.join_keys or []:
                if isinstance(pair, dict):
                    if pair.get("left_field_id"):
                        key_field_ids.add(str(pair["left_field_id"]))
                    if pair.get("right_field_id"):
                        key_field_ids.add(str(pair["right_field_id"]))
            if (
                rel.left_table_id in removed_table_ids
                or rel.right_table_id in removed_table_ids
                or bool(key_field_ids & affected_field_id_strs)
            ):
                rel.status = "NEEDS_REVALIDATION"
                rel.affected_reason = "关联依赖的表或连接键字段已发生 Schema 变更"
                invalidated_relations.append(str(rel.id))

        terms = db.scalars(
            select(SemanticTerm).where(
                SemanticTerm.dataset_id == dataset.id,
                SemanticTerm.status == "ACTIVE",
            )
        ).all()
        for term in terms:
            tid = term.target_id or ""
            if (
                (term.target_type == "FIELD" and tid in affected_field_id_strs)
                or (term.target_type == "TABLE" and tid in affected_table_id_strs)
                or (term.target_type == "METRIC" and tid in invalidated_metric_ids)
            ):
                term.status = "NEEDS_REVALIDATION"
                term.affected_reason = "术语绑定对象受最新 Schema 变更影响"
                invalidated_terms.append(term.name)

        examples = db.scalars(
            select(SqlExample).where(
                SqlExample.dataset_id == dataset.id,
                SqlExample.status == "ACTIVE",
            )
        ).all()
        for ex in examples:
            deps = {str(item) for item in (ex.dependency_field_ids or [])}
            if deps & affected_field_id_strs:
                ex.status = "NEEDS_REVALIDATION"
                ex.affected_reason = "示例依赖的字段已被删除或类型变更"
                invalidated_examples.append(str(ex.id))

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
                if isinstance(flt, dict) and flt.get("field_id")
            }
            if rule.table_id in removed_table_ids or bool(rule_fids & affected_field_id_strs):
                rule.status = "NEEDS_REVALIDATION"
                rule.affected_reason = "表级口径规则依赖的表或字段已发生 Schema 变更"
                invalidated_rules.append(rule.name)

    has_schema_change = bool(
        added_tables or removed_tables or added_fields or removed_fields or changed_type_fields
    )
    if has_schema_change:
        dataset.schema_revision += 1

    return {
        "has_schema_change": has_schema_change,
        "added_tables": added_tables,
        "removed_tables": removed_tables,
        "added_fields": added_fields,
        "removed_fields": removed_fields,
        "changed_type_fields": changed_type_fields,
        "invalidated_metrics": invalidated_metrics,
        "invalidated_relations": invalidated_relations,
        "invalidated_terms": invalidated_terms,
        "invalidated_examples": invalidated_examples,
        "invalidated_rules": invalidated_rules,
    }

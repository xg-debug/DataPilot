"""Phase 2 datasets, physical versioning, and semantic asset tables.

Revision ID: 0002_phase2_datasets_semantics
Revises: 0001_phase1_platform_base
Create Date: 2026-11-27 21:30:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0002_phase2_datasets_semantics"
down_revision = "0001_phase1_platform_base"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.create_table(
        "datasource",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=32), server_default="MYSQL", nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), server_default="3306", nullable=False),
        sa.Column("database_name", sa.String(length=128), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("config_ciphertext", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="CONNECTED", nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('MYSQL')", name="ck_datasource_kind"),
        sa.CheckConstraint("status IN ('CONNECTED', 'ERROR')", name="ck_datasource_status"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_datasource_owner_name", "datasource", ["owner_id", "name"], unique=False)

    op.create_table(
        "dataset",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("datasource_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("active_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("schema_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("semantic_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "timezone", sa.String(length=64), server_default="Asia/Shanghai", nullable=False
        ),
        sa.Column("status", sa.String(length=32), server_default="AVAILABLE", nullable=False),
        sa.Column("import_summary_json", json_type, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source_type IN ('EXCEL', 'CSV', 'MYSQL')",
            name="ck_dataset_source_type",
        ),
        sa.CheckConstraint(
            "status IN ('AVAILABLE', 'IMPORTING', 'REPLACING', 'CONNECTION_ERROR', "
            "'NEEDS_REPAIR', 'DELETED')",
            name="ck_dataset_status",
        ),
        sa.ForeignKeyConstraint(["datasource_id"], ["datasource.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_dataset_datasource_id", "dataset", ["datasource_id"], unique=False)
    op.create_index(
        "ix_dataset_owner_status_updated",
        "dataset",
        ["owner_id", "status", "updated_at"],
        unique=False,
    )

    op.create_table(
        "dataset_version",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "physical_schema", sa.String(length=64), server_default="imported", nullable=False
        ),
        sa.Column("status", sa.String(length=32), server_default="STAGING", nullable=False),
        sa.Column("source_object_key", sa.String(length=512), nullable=True),
        sa.Column("tables_manifest_json", json_type, nullable=True),
        sa.Column("skipped_empty_rows", sa.Integer(), server_default="0", nullable=False),
        sa.Column("row_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('STAGING', 'ACTIVE', 'RETIRED', 'FAILED', 'CLEANED')",
            name="ck_dataset_version_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_id", "revision", name="uq_dataset_version_dataset_revision"),
    )
    op.create_index(
        "ix_dataset_version_dataset_status",
        "dataset_version",
        ["dataset_id", "status"],
        unique=False,
    )

    if not is_sqlite:
        op.create_foreign_key(
            "fk_dataset_active_version_id",
            "dataset",
            "dataset_version",
            ["active_version_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "dataset_version_ref",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("version_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("query_attempt_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["version_id"], ["dataset_version.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dataset_version_ref_active",
        "dataset_version_ref",
        ["version_id", "released_at", "expires_at"],
        unique=False,
    )

    op.create_table(
        "dataset_table",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("physical_schema", sa.String(length=128), nullable=False),
        sa.Column("physical_name", sa.String(length=128), nullable=False),
        sa.Column("logical_name", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("object_type", sa.String(length=16), nullable=False),
        sa.Column("row_estimate", sa.Integer(), server_default="0", nullable=False),
        sa.Column("comment", sa.Text(), server_default="", nullable=False),
        sa.Column("active_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "object_type IN ('SHEET', 'TABLE', 'VIEW')",
            name="ck_dataset_table_object_type",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["dataset_version.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dataset_table_dataset_physical",
        "dataset_table",
        ["dataset_id", "physical_name"],
        unique=False,
    )

    op.create_table(
        "dataset_field",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("table_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("physical_name", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("data_type", sa.String(length=64), nullable=False),
        sa.Column("nullable", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("comment", sa.Text(), server_default="", nullable=False),
        sa.Column("business_description", sa.Text(), server_default="", nullable=False),
        sa.Column("is_query_allowed", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("sensitive_risk_reason", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column("metadata_json", json_type, nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_dataset_field_status",
        ),
        sa.ForeignKeyConstraint(["table_id"], ["dataset_table.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dataset_field_table_physical",
        "dataset_field",
        ["table_id", "physical_name"],
        unique=False,
    )

    op.create_table(
        "table_relation",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("left_table_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("right_table_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("join_keys", json_type, nullable=False),
        sa.Column("cardinality", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=32), server_default="MANUAL", nullable=False),
        sa.Column("risk_warning", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column("affected_reason", sa.String(length=255), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "cardinality IN ('1:1', '1:N', 'N:1', 'N:M')",
            name="ck_table_relation_cardinality",
        ),
        sa.CheckConstraint(
            "source IN ('PK_FK', 'AI_CANDIDATE', 'MANUAL')",
            name="ck_table_relation_source",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_table_relation_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["left_table_id"], ["dataset_table.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["right_table_id"], ["dataset_table.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_table_relation_dataset_status",
        "table_relation",
        ["dataset_id", "status"],
        unique=False,
    )

    op.create_table(
        "semantic_term",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("aliases", json_type, nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column("affected_reason", sa.String(length=255), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_semantic_term_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_semantic_term_dataset_name",
        "semantic_term",
        ["dataset_id", "name"],
        unique=False,
    )

    op.create_table(
        "metric_definition",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("table_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("aggregation", sa.String(length=32), nullable=False),
        sa.Column("field_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("filters", json_type, nullable=False),
        sa.Column("default_time_field_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column("affected_reason", sa.String(length=255), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "aggregation IN ('SUM', 'COUNT', 'COUNT_DISTINCT', 'AVG', 'MAX', 'MIN')",
            name="ck_metric_definition_aggregation",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_metric_definition_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["default_time_field_id"], ["dataset_field.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["field_id"], ["dataset_field.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["table_id"], ["dataset_table.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_metric_definition_dataset_name",
        "metric_definition",
        ["dataset_id", "name"],
        unique=False,
    )

    op.create_table(
        "sql_example",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("sql_text", sa.Text(), nullable=False),
        sa.Column("dialect", sa.String(length=32), nullable=False),
        sa.Column("business_note", sa.Text(), server_default="", nullable=False),
        sa.Column("dependency_field_ids", json_type, nullable=False),
        sa.Column("human_confirmed", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column("affected_reason", sa.String(length=255), nullable=True),
        sa.Column("schema_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("semantic_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("dialect IN ('postgresql', 'mysql')", name="ck_sql_example_dialect"),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_sql_example_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_sql_example_dataset_status_dialect",
        "sql_example",
        ["dataset_id", "status", "dialect"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.drop_index("ix_sql_example_dataset_status_dialect", table_name="sql_example")
    op.drop_table("sql_example")
    op.drop_index("ix_metric_definition_dataset_name", table_name="metric_definition")
    op.drop_table("metric_definition")
    op.drop_index("ix_semantic_term_dataset_name", table_name="semantic_term")
    op.drop_table("semantic_term")
    op.drop_index("ix_table_relation_dataset_status", table_name="table_relation")
    op.drop_table("table_relation")
    op.drop_index("ix_dataset_field_table_physical", table_name="dataset_field")
    op.drop_table("dataset_field")
    op.drop_index("ix_dataset_table_dataset_physical", table_name="dataset_table")
    op.drop_table("dataset_table")
    op.drop_index("ix_dataset_version_ref_active", table_name="dataset_version_ref")
    op.drop_table("dataset_version_ref")

    if not is_sqlite:
        op.drop_constraint("fk_dataset_active_version_id", "dataset", type_="foreignkey")

    op.drop_index("ix_dataset_version_dataset_status", table_name="dataset_version")
    op.drop_table("dataset_version")
    op.drop_index("ix_dataset_owner_status_updated", table_name="dataset")
    op.drop_index("ix_dataset_datasource_id", table_name="dataset")
    op.drop_table("dataset")
    op.drop_index("ix_datasource_owner_name", table_name="datasource")
    op.drop_table("datasource")

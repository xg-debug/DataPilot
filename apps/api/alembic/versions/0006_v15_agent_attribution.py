"""V1.5 multi-agent orchestration, pgvector RRF hybrid retrieval, semantic rules, and query trace.

Revision ID: 0006_v15_agent_attribution
Revises: 0005_phase5_assets_feedback
Create Date: 2026-12-02 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0006_v15_agent_attribution"
down_revision = "0005_phase5_assets_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    # 1. Extend metric_definition with declarative formula decomposition metadata
    op.add_column(
        "metric_definition",
        sa.Column("formula_type", sa.String(length=32), nullable=False, server_default="SIMPLE"),
    )
    op.add_column(
        "metric_definition",
        sa.Column("decomposition_json", json_type, nullable=True),
    )
    op.add_column(
        "metric_definition",
        sa.Column(
            "attribution_dimensions_json",
            json_type,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    if is_postgres:
        op.create_check_constraint(
            "ck_metric_definition_formula_type",
            "metric_definition",
            "formula_type IN ('SIMPLE', 'MULTIPLICATIVE', 'ADDITIVE', 'RATIO')",
        )

    # 2. Extend sql_example with staging provenance
    op.add_column(
        "sql_example",
        sa.Column("source", sa.String(length=32), nullable=False, server_default="MANUAL"),
    )
    op.add_column(
        "sql_example",
        sa.Column("source_turn_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    if is_postgres:
        op.create_check_constraint(
            "ck_sql_example_source",
            "sql_example",
            "source IN ('MANUAL', 'STAGING_FROM_TURN', 'FEEDBACK_FIX')",
        )

    # 3. Table-level mandatory business filter rules (FR-13 / AC-62)
    op.create_table(
        "semantic_rule",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("table_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("filter_spec_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"),
        sa.Column("affected_reason", sa.String(length=255), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'NEEDS_REVALIDATION', 'DISABLED')",
            name="ck_semantic_rule_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["table_id"], ["dataset_table.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_semantic_rule_dataset_table_status",
        "semantic_rule",
        ["dataset_id", "table_id", "status"],
    )

    # 4. Semantic embedding table (JSON fallback + optional PostgreSQL pgvector HNSW column)
    op.create_table(
        "semantic_embedding",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("embedding_model", sa.String(length=128), nullable=False, server_default=""),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "target_type IN ('TABLE', 'FIELD', 'METRIC', 'TERM', 'RULE', 'SQL_EXAMPLE')",
            name="ck_semantic_embedding_target_type",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_id", "target_type", "target_id", name="uq_sem_emb_target"),
    )
    op.create_index(
        "ix_semantic_embedding_owner_ds_type",
        "semantic_embedding",
        ["owner_id", "dataset_id", "target_type"],
    )

    if is_postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("ALTER TABLE semantic_embedding ADD COLUMN IF NOT EXISTS embedding_vec vector(1024)")
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_semantic_embedding_vec_hnsw "
            "ON semantic_embedding USING hnsw (embedding_vec vector_cosine_ops)"
        )

    # 5. End-to-end query observability trace (D-14 / AC-60)
    op.create_table(
        "query_trace",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("attempt_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("intent_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("routed_agent", sa.String(length=32), nullable=False, server_default="QueryAgent"),
        sa.Column("model_tier_usage_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "retrieved_evidence_json", json_type, nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("node_statuses_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("diagnosis_tree_json", json_type, nullable=True),
        sa.Column("sandbox_summary_json", json_type, nullable=True),
        sa.Column("total_duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["query_attempt.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_trace_turn_created", "query_trace", ["turn_id", "created_at"])
    op.create_index(
        "ix_query_trace_owner_ds_created",
        "query_trace",
        ["owner_id", "dataset_id", "created_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    op.drop_index("ix_query_trace_owner_ds_created", table_name="query_trace")
    op.drop_index("ix_query_trace_turn_created", table_name="query_trace")
    op.drop_table("query_trace")

    if is_postgres:
        op.execute("DROP INDEX IF EXISTS ix_semantic_embedding_vec_hnsw")
    op.drop_index("ix_semantic_embedding_owner_ds_type", table_name="semantic_embedding")
    op.drop_table("semantic_embedding")

    op.drop_index("ix_semantic_rule_dataset_table_status", table_name="semantic_rule")
    op.drop_table("semantic_rule")

    if is_postgres:
        op.drop_constraint("ck_sql_example_source", "sql_example", type_="check")
        op.drop_constraint("ck_metric_definition_formula_type", "metric_definition", type_="check")

    with op.batch_alter_table("sql_example") as batch_op:
        batch_op.drop_column("source_turn_id")
        batch_op.drop_column("source")

    with op.batch_alter_table("metric_definition") as batch_op:
        batch_op.drop_column("attribution_dimensions_json")
        batch_op.drop_column("decomposition_json")
        batch_op.drop_column("formula_type")

"""Phase 3 NL-to-SQL query session, turn, plan, clarification, execution, and result tables.

Revision ID: 0003_phase3_query_engine
Revises: 0002_phase2_datasets_semantics
Create Date: 2026-11-27 22:20:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0003_phase3_query_engine"
down_revision = "0002_phase2_datasets_semantics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.create_table(
        "query_session",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=200), server_default="未命名分析", nullable=False),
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
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_session_owner_created", "query_session", ["owner_id", "created_at"])
    op.create_index("ix_query_session_dataset_owner", "query_session", ["dataset_id", "owner_id"])

    op.create_table(
        "query_turn",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("parent_turn_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="CREATED", nullable=False),
        sa.Column("client_request_id", sa.String(length=128), nullable=True),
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
            "status IN ('CREATED', 'RUNNING', 'WAITING_CLARIFICATION', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'INTERRUPTED')",
            name="ck_query_turn_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_turn_id"], ["query_turn.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["query_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_turn_session_created", "query_turn", ["session_id", "created_at"])
    op.create_index(
        "ix_query_turn_owner_client_req", "query_turn", ["owner_id", "client_request_id"]
    )

    op.create_table(
        "query_attempt",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("attempt_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="CREATED", nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('CREATED', 'RUNNING', 'WAITING_CLARIFICATION', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'INTERRUPTED')",
            name="ck_query_attempt_status",
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["query_session.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("turn_id", "attempt_no", name="uq_query_attempt_turn_no"),
    )
    op.create_index("ix_query_attempt_owner_status", "query_attempt", ["owner_id", "status"])
    op.create_index("ix_query_attempt_session_status", "query_attempt", ["session_id", "status"])

    op.create_table(
        "query_plan_version",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("plan_json", json_type, nullable=False),
        sa.Column(
            "is_temporary_metric", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("schema_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("semantic_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("turn_id", "version_no", name="uq_query_plan_version_turn_no"),
    )
    op.create_index(
        "ix_query_plan_version_turn_created", "query_plan_version", ["turn_id", "created_at"]
    )

    op.create_table(
        "query_clarification",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("attempt_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("clarification_type", sa.String(length=48), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("options_json", json_type, nullable=False),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column("selection_json", json_type, nullable=True),
        sa.Column("status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ANSWERED', 'CANCELLED')",
            name="ck_query_clarification_status",
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["query_attempt.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_clarification_turn", "query_clarification", ["turn_id", "created_at"])

    op.create_table(
        "query_execution",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("attempt_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("repair_round", sa.Integer(), server_default="0", nullable=False),
        sa.Column("strategy", sa.String(length=16), nullable=False),
        sa.Column("sql_redacted", sa.Text(), nullable=False),
        sa.Column("bind_params_ciphertext", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("rows_returned", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=24), server_default="CREATED", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "strategy IN ('S0', 'S1', 'S2', 'S3')",
            name="ck_query_execution_strategy",
        ),
        sa.CheckConstraint(
            "status IN ('CREATED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="ck_query_execution_status",
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["query_attempt.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["plan_version_id"], ["query_plan_version.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_query_execution_attempt_created", "query_execution", ["attempt_id", "created_at"]
    )

    op.create_table(
        "query_result",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("result_location", sa.Text(), nullable=True),
        sa.Column("schema_json", json_type, nullable=False),
        sa.Column("preview_rows_json", json_type, nullable=False),
        sa.Column("chart_recommendation_json", json_type, nullable=True),
        sa.Column("row_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["query_execution.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["query_session.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_result_owner_created", "query_result", ["owner_id", "created_at"])
    op.create_index("ix_query_result_turn", "query_result", ["turn_id"])


def downgrade() -> None:
    op.drop_index("ix_query_result_turn", table_name="query_result")
    op.drop_index("ix_query_result_owner_created", table_name="query_result")
    op.drop_table("query_result")

    op.drop_index("ix_query_execution_attempt_created", table_name="query_execution")
    op.drop_table("query_execution")

    op.drop_index("ix_query_clarification_turn", table_name="query_clarification")
    op.drop_table("query_clarification")

    op.drop_index("ix_query_plan_version_turn_created", table_name="query_plan_version")
    op.drop_table("query_plan_version")

    op.drop_index("ix_query_attempt_session_status", table_name="query_attempt")
    op.drop_index("ix_query_attempt_owner_status", table_name="query_attempt")
    op.drop_table("query_attempt")

    op.drop_index("ix_query_turn_owner_client_req", table_name="query_turn")
    op.drop_index("ix_query_turn_session_created", table_name="query_turn")
    op.drop_table("query_turn")

    op.drop_index("ix_query_session_dataset_owner", table_name="query_session")
    op.drop_index("ix_query_session_owner_created", table_name="query_session")
    op.drop_table("query_session")

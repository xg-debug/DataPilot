"""Phase 5 saved analysis, authorized export job, and three-state feedback tables.

Revision ID: 0005_phase5_assets_feedback
Revises: 0004_phase4_strategy_artifacts
Create Date: 2026-01-01 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0005_phase5_assets_feedback"
down_revision = "0004_phase4_strategy_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.add_column(
        "query_result",
        sa.Column("source_dataset_version_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "query_result",
        sa.Column(
            "is_full_snapshot", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
    )

    op.create_table(
        "saved_analysis",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("plan_json", json_type, nullable=False),
        sa.Column("dependency_snapshot_json", json_type, nullable=False),
        sa.Column("latest_result_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("latest_snapshot_json", json_type, nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_run_status", sa.String(length=32), server_default="SUCCEEDED", nullable=False
        ),
        sa.Column("last_run_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_run_error_message", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="ACTIVE", nullable=False),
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
            "status IN ('ACTIVE', 'NEEDS_REPAIR', 'DATASET_DELETED', 'DELETED')",
            name="ck_saved_analysis_status",
        ),
        sa.CheckConstraint(
            "last_run_status IN ('SUCCEEDED', 'FAILED')",
            name="ck_saved_analysis_last_run_status",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["latest_result_id"], ["query_result.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_saved_analysis_owner_status_updated",
        "saved_analysis",
        ["owner_id", "status", "updated_at"],
    )
    op.create_index("ix_saved_analysis_dataset", "saved_analysis", ["dataset_id"])

    op.create_table(
        "export_job",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("result_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("background_task_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("file_object_key", sa.Text(), nullable=True),
        sa.Column("filename", sa.String(length=255), server_default="", nullable=False),
        sa.Column("format", sa.String(length=16), nullable=False),
        sa.Column("scope", sa.String(length=24), nullable=False),
        sa.Column("source_mode", sa.String(length=32), nullable=False),
        sa.Column("source_dataset_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "export_executed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("snapshot_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "is_complete_coverage", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column("row_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=24), server_default="SUCCEEDED", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint("format IN ('CSV', 'XLSX')", name="ck_export_job_format"),
        sa.CheckConstraint(
            "scope IN ('FULL_RESULT', 'CURRENT_VIEW')", name="ck_export_job_scope"
        ),
        sa.CheckConstraint(
            "source_mode IN ('EXCEL_VERSION', 'MYSQL_REQUERY', 'SAVED_SNAPSHOT')",
            name="ck_export_job_source_mode",
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'EXPIRED', 'DELETED')",
            name="ck_export_job_status",
        ),
        sa.ForeignKeyConstraint(
            ["background_task_id"], ["background_task.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["execution_id"], ["query_execution.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["result_id"], ["query_result.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_export_job_owner_created", "export_job", ["owner_id", "created_at"])
    op.create_index("ix_export_job_dataset", "export_job", ["dataset_id"])

    op.create_table(
        "query_feedback",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("turn_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("plan_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("feedback_type", sa.String(length=24), nullable=False),
        sa.Column("reason_type", sa.String(length=64), nullable=True),
        sa.Column("comment", sa.Text(), server_default="", nullable=False),
        sa.Column("status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column("resolution_type", sa.String(length=32), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("history_json", json_type, nullable=False),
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
            "feedback_type IN ('accurate', 'inaccurate')", name="ck_query_feedback_type"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RESOLVED', 'CLOSED')", name="ck_query_feedback_status"
        ),
        sa.CheckConstraint(
            "resolution_type IS NULL OR resolution_type IN ('FIXED', 'NO_FIX_NEEDED')",
            name="ck_query_feedback_resolution_type",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["dataset.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["execution_id"], ["query_execution.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["plan_version_id"], ["query_plan_version.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["query_session.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["turn_id"], ["query_turn.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_query_feedback_dataset_status", "query_feedback", ["dataset_id", "status", "created_at"]
    )
    op.create_index("ix_query_feedback_owner_status", "query_feedback", ["owner_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_query_feedback_owner_status", table_name="query_feedback")
    op.drop_index("ix_query_feedback_dataset_status", table_name="query_feedback")
    op.drop_table("query_feedback")

    op.drop_index("ix_export_job_dataset", table_name="export_job")
    op.drop_index("ix_export_job_owner_created", table_name="export_job")
    op.drop_table("export_job")

    op.drop_index("ix_saved_analysis_dataset", table_name="saved_analysis")
    op.drop_index("ix_saved_analysis_owner_status_updated", table_name="saved_analysis")
    op.drop_table("saved_analysis")

    with op.batch_alter_table("query_result") as batch_op:
        batch_op.drop_column("is_full_snapshot")
        batch_op.drop_column("source_dataset_version_id")

"""Phase 4 strategy artifacts audit column on query_execution.

Revision ID: 0004_phase4_strategy_artifacts
Revises: 0003_phase3_query_engine
Create Date: 2026-12-01 14:30:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0004_phase4_strategy_artifacts"
down_revision = "0003_phase3_query_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.add_column(
        "query_execution",
        sa.Column("strategy_artifact_json", json_type, nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("query_execution") as batch_op:
        batch_op.drop_column("strategy_artifact_json")

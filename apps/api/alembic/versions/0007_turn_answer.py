"""Keep answers independently of optional SQL results."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0007_turn_answer"
down_revision = "0006_v15_agent_attribution"


def upgrade() -> None:
    op.add_column("query_turn", sa.Column("answer_json", sa.JSON().with_variant(JSONB(), "postgresql")))


def downgrade() -> None:
    op.drop_column("query_turn", "answer_json")

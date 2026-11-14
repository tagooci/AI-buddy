"""Persist the per-user boundary for agent conversation context."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_context_resets",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("reset_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("agent_context_resets")

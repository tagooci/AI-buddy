"""Persist per-task outcomes without changing legacy message statuses."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("answer_details", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("messages", "answer_details")

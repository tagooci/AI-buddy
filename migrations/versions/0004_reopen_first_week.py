"""Remember an explicitly reopened first week.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "adaptation_profiles",
        sa.Column("first_week_reopened", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("adaptation_profiles", "first_week_reopened")

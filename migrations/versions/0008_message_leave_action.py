"""Store server-owned leave button actions separately from chat text."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("leave_action", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("messages", "leave_action")

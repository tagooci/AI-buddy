"""Durable partial drafts and replay-safe input collection."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "jira_leave_operations",
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.add_column(
        "jira_leave_operations", sa.Column("sending_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        "UPDATE jira_leave_operations o SET created_at=m.created_at FROM messages m WHERE o.origin_id=CAST(m.id AS text)"
    )
    op.create_table(
        "jira_leave_inputs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("jira_leave_inputs")
    op.drop_column("jira_leave_operations", "sending_at")
    op.drop_column("jira_leave_operations", "created_at")

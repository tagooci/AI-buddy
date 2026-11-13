"""Allow independent checkpointed runs and cooperative pause/resume."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_index("uq_requests_one_processing_per_user", table_name="message_requests")
    op.drop_constraint("ck_requests_state", "message_requests", type_="check")
    op.create_check_constraint(
        "ck_requests_state",
        "message_requests",
        "state IN ('processing', 'stopping', 'paused', 'completed', 'failed')",
    )
    op.drop_constraint("ck_messages_role_status", "messages", type_="check")
    op.create_check_constraint(
        "ck_messages_role_status",
        "messages",
        "(role = 'user' AND status IN ('processing','stopping','paused','completed','failed')) OR "
        "(role = 'assistant' AND status IN ('answered','needs_clarification','insufficient_context'))",
    )
    op.create_index(
        "uq_requests_one_active_per_message",
        "message_requests",
        ["user_message_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('processing', 'stopping', 'paused')"),
    )
    # LangGraph owns its checkpoint schema. Use its supported migration mechanism on a
    # separate autocommit connection (setup creates indexes concurrently).
    from langgraph.checkpoint.postgres import PostgresSaver

    url = op.get_bind().engine.url.render_as_string(hide_password=False)
    with PostgresSaver.from_conn_string(
        url.replace("postgresql+psycopg://", "postgresql://", 1)
    ) as saver:
        saver.setup()


def downgrade():
    # Retain question text, answers and checkpoint tables. Old application versions
    # cannot represent a paused run or several active runs, so retire those attempts.
    op.execute(
        "UPDATE message_requests SET state='failed', error_code='PROCESSING_INTERRUPTED' "
        "WHERE state IN ('processing', 'stopping', 'paused')"
    )
    op.execute(
        "UPDATE messages SET status='failed' "
        "WHERE role='user' AND status IN ('processing', 'stopping', 'paused')"
    )
    op.drop_index("uq_requests_one_active_per_message", table_name="message_requests")
    op.drop_constraint("ck_requests_state", "message_requests", type_="check")
    op.create_check_constraint(
        "ck_requests_state", "message_requests", "state IN ('processing', 'completed', 'failed')"
    )
    op.drop_constraint("ck_messages_role_status", "messages", type_="check")
    op.create_check_constraint(
        "ck_messages_role_status",
        "messages",
        "(role = 'user' AND status IN ('processing','completed','failed')) OR "
        "(role = 'assistant' AND status IN ('answered','needs_clarification','insufficient_context'))",
    )
    op.create_index(
        "uq_requests_one_processing_per_user",
        "message_requests",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("state = 'processing'"),
    )

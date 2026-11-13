"""Resolve chat buttons to owned persisted drafts; never accept a draft ID from the UI."""

from sqlalchemy import String, cast, select

from agent.leave_store import leave_operations
from app.errors import ApiError
from app.extensions import db
from app.models import Message


def draft_for_message(user_id, message_id):
    row = (
        db.session.execute(
            select(leave_operations)
            .join(
                Message,
                (leave_operations.c.origin_id == cast(Message.reply_to_id, String))
                | (Message.leave_action["draft_id"].as_string() == leave_operations.c.id),
            )
            .where(
                Message.id == message_id,
                Message.user_id == user_id,
                Message.role == "assistant",
                leave_operations.c.user_id == str(user_id),
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ApiError("LEAVE_DRAFT_NOT_FOUND", "Черновик заявки не найден.", 404)
    return dict(row)


def list_drafts(user_id):
    from sqlalchemy import func

    where = (
        leave_operations.c.user_id == str(user_id),
        leave_operations.c.state.in_(["draft", "cancelled", "collecting"]),
    )
    count = db.session.execute(
        select(func.count()).select_from(leave_operations).where(*where)
    ).scalar_one()
    rows = db.session.execute(
        select(leave_operations)
        .where(*where)
        .order_by(leave_operations.c.created_at.desc(), leave_operations.c.id.desc())
        .limit(50)
    ).mappings()
    return {
        "draft_count": count,
        "drafts": [
            {
                "id": row["id"],
                "summary": row["payload"].get("summary") or "Незаконченная заявка",
                "starts_at": row["payload"].get("starts_at", ""),
                "ends_at": row["payload"].get("ends_at", ""),
                "state": row["state"],
            }
            for row in rows
        ],
    }

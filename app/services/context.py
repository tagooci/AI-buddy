from datetime import datetime
from uuid import UUID

from flask import current_app
from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.extensions import db
from app.models import AgentContextReset, Message, utc_now
from contracts.agent import HistoryMessage


def reset_agent_context(user_id: UUID) -> None:
    statement = insert(AgentContextReset).values(user_id=user_id, reset_at=utc_now())
    with db.session.begin():
        db.session.execute(
            statement.on_conflict_do_update(
                index_elements=[AgentContextReset.user_id],
                set_={
                    "reset_at": func.greatest(
                        AgentContextReset.reset_at, statement.excluded.reset_at
                    )
                },
            )
        )


def get_answer_context(message_id: UUID) -> tuple[str, list[HistoryMessage], datetime | None]:
    """Return plain data; close the read transaction before calling the handler."""
    with db.session.begin():
        question = db.session.get(Message, message_id)
        if question is None or question.role != "user":
            raise RuntimeError("The question does not exist.")

        reset = db.session.get(AgentContextReset, question.user_id)
        reset_at = reset.reset_at if reset else None
        query = (
            select(Message.role, Message.content)
            .where(
                Message.user_id == question.user_id,
                tuple_(Message.created_at, Message.id) < (question.created_at, question.id),
                Message.status.in_(
                    ["completed", "answered", "needs_clarification", "insufficient_context"]
                ),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(current_app.config["AGENT_HISTORY_LIMIT"])
        )
        if reset_at is not None:
            parent = aliased(Message)
            query = query.outerjoin(parent, parent.id == Message.reply_to_id).where(
                Message.created_at > reset_at,
                func.coalesce(parent.created_at, Message.created_at) > reset_at,
            )
        rows = db.session.execute(query).all()
        history = [HistoryMessage(role=row.role, content=row.content) for row in reversed(rows)]
        question_text = question.content
        if question.leave_action:
            action = question.leave_action
            verb = "Отправить" if action["decision"] == "confirm" else "Отменить"
            question_text = f"{verb} заявку {action['draft_id']}"
    return question_text, history, reset_at

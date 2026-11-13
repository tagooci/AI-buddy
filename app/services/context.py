from uuid import UUID

from flask import current_app
from sqlalchemy import select, tuple_

from app.extensions import db
from app.models import Message
from contracts.agent import HistoryMessage


def get_answer_context(message_id: UUID) -> tuple[str, list[HistoryMessage]]:
    """Return plain data; close the read transaction before calling the handler."""
    with db.session.begin():
        question = db.session.get(Message, message_id)
        if question is None or question.role != "user":
            raise RuntimeError("The question does not exist.")

        rows = db.session.execute(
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
        ).all()
        history = [HistoryMessage(role=row.role, content=row.content) for row in reversed(rows)]
        question_text = question.content
        if question.leave_action:
            action = question.leave_action
            verb = "Отправить" if action["decision"] == "confirm" else "Отменить"
            question_text = f"{verb} заявку {action['draft_id']}"
    return question_text, history

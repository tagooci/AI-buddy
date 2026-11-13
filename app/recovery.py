from datetime import UTC, datetime, timedelta
from uuid import UUID

from flask import current_app
from sqlalchemy import select

from app.errors import ApiError
from app.extensions import db
from app.models import MessageRequest


def processing_cutoff() -> datetime:
    return datetime.now(UTC) - timedelta(seconds=current_app.config["PROCESSING_TIMEOUT_SECONDS"])


def processing_expired(attempt: MessageRequest) -> bool:
    return attempt.updated_at <= processing_cutoff()


def mark_interrupted(attempt: MessageRequest) -> None:
    attempt.state = "paused"
    attempt.error_code = "PROCESSING_INTERRUPTED"
    if attempt.user_message.status in {"processing", "stopping"}:
        attempt.user_message.status = "paused"


def interrupted_error(message_id: UUID) -> ApiError:
    return ApiError(
        "PROCESSING_INTERRUPTED",
        "Обработка была прервана или превысила допустимый срок. Повторите вопрос через retry.",
        503,
        True,
        message_id,
    )


def timeout_error(message_id: UUID) -> ApiError:
    return ApiError(
        "AGENT_TIMEOUT",
        "Истекло время ожидания ответа. Повторите вопрос через retry.",
        504,
        True,
        message_id,
    )


def recover_expired_requests(user_id: UUID) -> int:
    """Commit expired states before starting any new attempt for this user."""
    with db.session.begin():
        attempts = list(
            db.session.scalars(
                select(MessageRequest)
                .where(
                    MessageRequest.user_id == user_id,
                    MessageRequest.state.in_(["processing", "stopping"]),
                    MessageRequest.updated_at <= processing_cutoff(),
                )
                .with_for_update(skip_locked=True)
            )
        )
        for attempt in attempts:
            mark_interrupted(attempt)
    return len(attempts)

import base64
import binascii
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import selectinload

from app.errors import ApiError
from app.extensions import db
from app.models import Message
from app.services.recovery import recover_expired_requests


def _encode_cursor(message: Message) -> str:
    payload = [message.created_at.astimezone(UTC).isoformat(), str(message.id)]
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        if not cursor or len(cursor) > 512:
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        payload = json.loads(raw)
        if not isinstance(payload, list) or len(payload) != 2:
            raise ValueError
        if not all(isinstance(value, str) for value in payload):
            raise ValueError
        created_at = datetime.fromisoformat(payload[0])
        if created_at.tzinfo is None:
            raise ValueError
        return created_at.astimezone(UTC), UUID(payload[1])
    except (ValueError, binascii.Error, OverflowError) as error:
        raise ApiError("INVALID_REQUEST", "Некорректный курсор before.") from error


def serialize_message(message: Message) -> dict[str, Any]:
    return {
        "id": str(message.id),
        "role": message.role,
        "content": message.content,
        "status": message.status,
        "sources": [
            {"title": source.title, "section": source.section, "url": source.url}
            for source in message.sources
        ],
        "created_at": message.created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }


def get_message_page(user_id: UUID, limit: int = 20, before: str | None = None) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise ApiError("INVALID_REQUEST", "Параметр limit должен быть целым числом от 1 до 100.")

    statement = select(Message).where(Message.user_id == user_id)
    if before is not None:
        created_at, message_id = _decode_cursor(before)
        statement = statement.where(
            tuple_(Message.created_at, Message.id) < (created_at, message_id)
        )

    recover_expired_requests(user_id)
    statement = (
        statement.options(selectinload(Message.sources))
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit + 1)
    )
    messages = list(db.session.scalars(statement))
    has_more = len(messages) > limit
    page = messages[:limit]

    return {
        "messages": [serialize_message(message) for message in reversed(page)],
        "next_before": _encode_cursor(page[-1]) if has_more else None,
        "has_more": has_more,
    }

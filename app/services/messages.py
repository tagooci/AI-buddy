import base64
import binascii
import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import selectinload

from agent.leave_presentation import display_date
from agent.leave_store import leave_operations
from app.errors import ApiError
from app.extensions import db
from app.models import Message, MessageRequest
from app.recovery import recover_expired_requests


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
    content = message.content
    confirmation = None
    legacy = re.fullmatch(r"(Отправить|Отменить) заявку ([a-f0-9]{32})[.!]?", content, re.I)
    if message.role == "user" and legacy:
        owned = db.session.execute(
            select(leave_operations.c.id).where(
                leave_operations.c.id == legacy.group(2),
                leave_operations.c.user_id == str(message.user_id),
            )
        ).scalar_one_or_none()
        if owned:
            content = (
                "Подтвердить отправку заявки"
                if legacy.group(1).casefold() == "отправить"
                else "Отменить заявку"
            )
    if message.role == "assistant" and message.reply_to_id:
        draft = (
            db.session.execute(
                select(leave_operations).where(
                    leave_operations.c.user_id == str(message.user_id),
                    (
                        leave_operations.c.id == message.leave_action["draft_id"]
                        if (message.leave_action or {}).get("kind") == "draft_preview"
                        else leave_operations.c.origin_id == str(message.reply_to_id)
                    ),
                )
            )
            .mappings()
            .one_or_none()
        )
        if draft:
            confirmation = {"state": draft["state"]}
            if draft["payload"].get("summary"):
                title = draft["payload"]["summary"]
                confirmation["summary"] = title
                if re.search(r"(?m)^(?:- )?Название:", content):
                    content = re.sub(
                        r"(?m)^((?:- )?Название:)[^\n]*", lambda m: m[1] + " " + title, content
                    )
                else:
                    content = re.sub(
                        r"Название:.*?(?=\sВид:)", lambda _: "Название: " + title, content
                    )
            payload = draft["payload"]
            for name, key in [("Начало", "starts_at"), ("Окончание", "ends_at")]:
                if payload.get(key):
                    content = re.sub(
                        r"(?m)^(- " + name + r":)[^\n]*",
                        lambda m: m[1] + " " + display_date(payload[key]),
                        content,
                    )
            label = (draft["result"] or {}).get("kind_label")
            if label:
                content = re.sub(r"(?m)^(- Вид:)[^\n]*", lambda m: m[1] + " " + label, content)
            content = re.sub(r" \(UTC[+-]\d{4}\)", "", content)
            # Older saved previews still work with buttons, without exposing their command.
            content = content.replace(
                f"Для отправки напишите:\nОтправить заявку {draft['id']}",
                "Проверьте данные и подтвердите отправку.",
            )
    result = {
        "id": str(message.id),
        "role": message.role,
        "content": content,
        "status": message.status,
        "sources": [
            {"title": source.title, "section": source.section, "url": source.url}
            for source in message.sources
        ],
        "created_at": message.created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
    if message.role == "user" and message.status == "failed":
        error_code = db.session.scalar(
            select(MessageRequest.error_code)
            .where(MessageRequest.user_message_id == message.id)
            .order_by(MessageRequest.created_at.desc())
            .limit(1)
        )
        if error_code in {"GITHUB_RATE_LIMIT", "GITHUB_NOT_FOUND"}:
            result["error_code"] = error_code
    if message.reply_to_id is not None:
        result["reply_to_id"] = str(message.reply_to_id)
    if message.role == "user" and message.status in {"processing", "stopping"}:
        started_at = db.session.scalar(
            select(MessageRequest.created_at).where(
                MessageRequest.user_message_id == message.id,
                MessageRequest.state.in_(["processing", "stopping"]),
            )
        )
        if started_at is not None:
            result["processing_started_at"] = started_at.astimezone(UTC).isoformat()
    details = message.answer_details or {}
    if "processing_seconds" in details:
        result["processing_seconds"] = details["processing_seconds"]
    if details.get("tasks"):
        result["task_results"] = details["tasks"]
        result["partial"] = any(t["state"] != "complete" for t in result["task_results"])
    if confirmation is not None:
        result["confirmation"] = confirmation
    if message.role == "assistant" and (message.leave_action or {}).get("kind") == "draft_list":
        from app.services.leave_actions import list_drafts

        result.update(list_drafts(message.user_id))
    return result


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

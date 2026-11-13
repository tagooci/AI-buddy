from typing import Any
from uuid import UUID

from flask import Blueprint, g, request
from pydantic import ValidationError

from app.errors import ApiError
from app.schemas.adaptation import ArchiveAdaptationTasksRequest, UpdateAdaptationTaskRequest
from app.schemas.messages import CreateMessageRequest, RetryMessageRequest
from app.services.adaptation import archive_checklist_tasks, get_checklist, update_checklist
from app.services.messages import get_message_page
from app.services.submissions import create_message, retry_message

api = Blueprint("api", __name__, url_prefix="/api")


@api.get("/adaptation")
def get_adaptation() -> dict[str, Any]:
    return get_checklist(g.user_id)


@api.post("/adaptation/archive")
def archive_adaptation_tasks() -> dict[str, Any]:
    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        payload = ArchiveAdaptationTasksRequest.model_validate(request.get_json())
    except ValidationError as error:
        raise ApiError("INVALID_REQUEST", "Ожидается непустой список строк task_ids.") from error
    return archive_checklist_tasks(g.user_id, payload.task_ids)


@api.patch("/adaptation/tasks/<task_id>")
def patch_adaptation_task(task_id: str) -> dict[str, Any]:
    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        payload = UpdateAdaptationTaskRequest.model_validate(request.get_json())
    except ValidationError as error:
        raise ApiError(
            "INVALID_REQUEST", "Ожидается только поле completed со значением true или false."
        ) from error
    return update_checklist(g.user_id, task_id, payload.completed)


@api.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@api.get("/messages")
def get_messages() -> dict[str, Any]:
    if len(request.args.getlist("limit")) > 1 or len(request.args.getlist("before")) > 1:
        raise ApiError("INVALID_REQUEST", "Параметры limit и before нельзя передавать повторно.")

    raw_limit = request.args.get("limit", "20")
    if not raw_limit.isascii() or not raw_limit.isdecimal() or len(raw_limit) > 3:
        raise ApiError("INVALID_REQUEST", "Параметр limit должен быть целым числом от 1 до 100.")

    return get_message_page(g.user_id, int(raw_limit), request.args.get("before"))


@api.post("/messages")
def post_message() -> tuple[dict[str, Any], int]:
    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        payload = CreateMessageRequest.model_validate(request.get_json())
    except ValidationError as error:
        if any(item["type"] == "string_too_long" for item in error.errors()):
            raise ApiError(
                "MESSAGE_TOO_LARGE", "Текст не должен превышать 10000 символов.", 413
            ) from error
        raise ApiError(
            "INVALID_REQUEST",
            "Ожидаются непустой text и UUID client_request_id без дополнительных полей.",
        ) from error
    return create_message(g.user_id, payload.text, payload.client_request_id)


@api.post("/messages/<message_id>/retry")
def retry_message_request(message_id: str) -> tuple[dict[str, Any], int]:
    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        question_id = UUID(message_id)
    except ValueError as error:
        raise ApiError("INVALID_REQUEST", "message_id должен быть UUID.") from error
    try:
        payload = RetryMessageRequest.model_validate(request.get_json())
    except ValidationError as error:
        raise ApiError(
            "INVALID_REQUEST", "Ожидается UUID client_request_id без дополнительных полей."
        ) from error
    return retry_message(g.user_id, question_id, payload.client_request_id)


@api.post("/messages/<uuid:message_id>/<action>")
def control_message(message_id: UUID, action: str):
    if action not in {"stop", "resume"}:
        raise ApiError("INVALID_REQUEST", "Неизвестное действие.", 404)
    from app.services.runs import control_run

    return control_run(g.user_id, message_id, action)


@api.get("/messages/<uuid:message_id>")
def message_status(message_id: UUID):
    from sqlalchemy import select

    from app.extensions import db
    from app.models import Message
    from app.services.messages import serialize_message

    question = db.session.scalar(
        select(Message).where(
            Message.id == message_id, Message.user_id == g.user_id, Message.role == "user"
        )
    )
    if question is None:
        raise ApiError("MESSAGE_NOT_FOUND", "Сообщение не найдено.", 404)
    response = {"user_message": serialize_message(question)}
    answer = db.session.scalar(
        select(Message).where(Message.reply_to_id == message_id, Message.user_id == g.user_id)
    )
    if answer:
        response["assistant_message"] = serialize_message(answer)
    return response

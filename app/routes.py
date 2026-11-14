from typing import Any
from uuid import UUID

from flask import Blueprint, g, request
from pydantic import ValidationError

from app.errors import ApiError
from app.schemas.adaptation import ArchiveAdaptationTasksRequest, UpdateAdaptationTaskRequest
from app.schemas.messages import CreateMessageRequest, RetryMessageRequest
from app.services.adaptation import archive_checklist_tasks, get_checklist, update_checklist
from app.services.context import reset_agent_context
from app.services.messages import get_message_page
from app.services.submissions import create_message, retry_message

api = Blueprint("api", __name__, url_prefix="/api")


@api.get("/adaptation")
def get_adaptation() -> dict[str, Any]:
    return get_checklist(g.user_id, request.args.get("track", "adaptation"))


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
    return update_checklist(
        g.user_id,
        task_id,
        payload.completed,
        payload.expected_completed,
        request.args.get("track", "adaptation"),
    )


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


@api.post("/messages/reset-context")
def post_context_reset() -> dict[str, str]:
    reset_agent_context(g.user_id)
    return {"status": "ok"}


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


@api.route("/messages/<uuid:message_id>/leave-decision", methods=["GET", "POST"])
def leave_decision(message_id: UUID):
    from app.extensions import db
    from app.schemas.messages import LeaveDecisionRequest
    from app.services.leave_actions import draft_for_message

    if request.method == "GET":
        row = draft_for_message(g.user_id, message_id)
        return {"state": row["state"], "summary": row["payload"].get("summary", "")}
    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        payload = LeaveDecisionRequest.model_validate(request.get_json())
    except ValidationError as error:
        raise ApiError("INVALID_REQUEST", "Укажите решение и client_request_id.") from error
    with db.session.begin():
        draft = draft_for_message(g.user_id, message_id)
    text = "Подтвердить отправку заявки" if payload.decision == "confirm" else "Отменить заявку"
    return create_message(
        g.user_id,
        text,
        payload.client_request_id,
        leave_action={"decision": payload.decision, "draft_id": draft["id"]},
    )


@api.get("/leave-drafts")
def leave_drafts():
    from app.services.leave_actions import list_drafts

    return list_drafts(g.user_id)


@api.post("/leave-drafts/<draft_id>/delete")
def delete_leave_draft(draft_id: str):
    import re

    from agent.config import AgentConfig, _database_engine
    from agent.leave_store import LeaveStore
    from contracts.agent import AgentError

    if not re.fullmatch(r"[a-f0-9]{32}", draft_id):
        raise ApiError("LEAVE_DRAFT_NOT_FOUND", "Черновик не найден.", 404)
    try:
        row = LeaveStore(_database_engine(AgentConfig.from_env().database_url)).delete(
            g.user_id, draft_id
        )
    except AgentError as error:
        raise ApiError(error.code, error.message, 404) from error
    if row["state"] != "deleted":
        raise ApiError(
            "LEAVE_DRAFT_ALREADY_SENT", "Отправка уже началась. Этот черновик нельзя удалить.", 409
        )
    return {"state": "deleted"}


@api.post("/messages/<uuid:message_id>/leave-title")
def rename_leave_draft(message_id: UUID):
    from pydantic import BaseModel, ConfigDict, Field

    from agent.clients.jira import JiraError
    from agent.config import AgentConfig, _database_engine
    from agent.leave_store import LeaveStore
    from app.extensions import db
    from app.services.leave_actions import draft_for_message
    from contracts.agent import AgentError

    class Payload(BaseModel):
        model_config = ConfigDict(extra="forbid")
        summary: str = Field(strict=True, min_length=1, max_length=255)

    if request.mimetype != "application/json":
        raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается Content-Type: application/json.", 415)
    try:
        payload = Payload.model_validate(request.get_json())
    except ValidationError as error:
        raise ApiError(
            "INVALID_REQUEST", "Укажите название длиной от 1 до 255 символов."
        ) from error
    with db.session.begin():
        draft = draft_for_message(g.user_id, message_id)
    try:
        return LeaveStore(_database_engine(AgentConfig.from_env().database_url)).rename(
            g.user_id, draft["id"], payload.summary
        )
    except (AgentError, JiraError) as error:
        raise ApiError(
            error.code, error.message, 409 if error.code == "LEAVE_DRAFT_LOCKED" else 400
        ) from error


@api.route("/messages/<uuid:message_id>/leave-edit", methods=["GET", "POST"])
def edit_leave_draft(message_id: UUID):
    from pydantic import BaseModel, ConfigDict, Field

    from agent.clients.jira import JiraError
    from agent.config import AgentConfig, _database_engine
    from agent.leave_store import LeaveStore
    from agent.tools.jira_leave import JiraLeaveTools
    from app.extensions import db
    from app.services.leave_actions import draft_for_message
    from contracts.agent import AgentError

    with db.session.begin():
        row = draft_for_message(g.user_id, message_id)
    if row["state"] != "draft":
        raise ApiError("LEAVE_DRAFT_LOCKED", "Редактирование доступно только до отправки.", 409)
    tools = JiraLeaveTools.from_env()
    try:
        options = next(
            f.options for f in tools.get_leave_fields() if f.id == tools.config.kind_field
        )
        if request.method == "GET":
            return {"values": row["payload"], "options": [o.model_dump() for o in options]}
        if request.mimetype != "application/json":
            raise ApiError("UNSUPPORTED_MEDIA_TYPE", "Ожидается JSON.", 415)

        class Payload(BaseModel):
            model_config = ConfigDict(extra="forbid", strict=True)
            summary: str = Field(min_length=1, max_length=255)
            kind_id: str
            starts_at: str
            ends_at: str

        try:
            payload = Payload.model_validate(request.get_json()).model_dump()
        except ValidationError as error:
            raise ApiError(
                "INVALID_REQUEST", "Проверьте название, вид отсутствия и даты.", 400
            ) from error
        tools.validate_leave_request(**payload)
        if "\n" in payload["summary"] or "\r" in payload["summary"]:
            raise ApiError("INVALID_REQUEST", "Название должно быть одной строкой.", 400)
        payload["summary"] = payload["summary"].strip()
        label = next(o.label for o in options if o.id == payload["kind_id"])
        return LeaveStore(_database_engine(AgentConfig.from_env().database_url)).edit(
            g.user_id, row["id"], payload, label
        )
    except (AgentError, JiraError) as error:
        raise ApiError(
            error.code, error.message, 409 if error.code == "LEAVE_DRAFT_LOCKED" else 400
        ) from error

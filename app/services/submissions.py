import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID

from flask import current_app, g
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.errors import ApiError
from app.extensions import db
from app.models import Message, MessageRequest, MessageSource, utc_now
from app.recovery import (
    interrupted_error,
    processing_expired,
    recover_expired_requests,
    timeout_error,
)
from app.services.messages import serialize_message
from contracts.agent import AgentAnswer

AGENT_ERROR_STATUSES = {
    "INVALID_REQUEST": 400,
    "USER_CONTEXT_REQUIRED": 403,
    "TEAM_NOT_READY": 503,
    "TEAM_UNAVAILABLE": 503,
    "GITHUB_CONFIGURATION_ERROR": 503,
    "GITHUB_UNAVAILABLE": 503,
    "GITHUB_NOT_FOUND": 404,
    "GITHUB_RATE_LIMIT": 429,
    "GITHUB_PAGE_LIMIT": 422,
    "GITHUB_RESPONSE_TOO_LARGE": 502,
    "JIRA_FORBIDDEN": 403,
    "JIRA_CONFIGURATION_ERROR": 503,
    "JIRA_UNAVAILABLE": 503,
    "JIRA_UNAUTHORIZED": 503,
    "JIRA_TIMEOUT": 504,
    "JIRA_NOT_FOUND": 404,
    "JIRA_RATE_LIMITED": 429,
    "JIRA_INVALID_REQUEST": 400,
    "JIRA_INVALID_RESPONSE": 502,
    "TOOL_RESULT_TOO_LARGE": 422,
    "AGENT_CONFIGURATION_ERROR": 500,
    "DATABASE_UNAVAILABLE": 503,
    "SEARCH_NOT_READY": 503,
    "SEARCH_UNAVAILABLE": 503,
    "MODEL_UNAVAILABLE": 503,
    "AGENT_TIMEOUT": 504,
    "INVALID_AGENT_RESPONSE": 502,
}


@dataclass(frozen=True)
class PendingMessage:
    attempt_id: UUID
    message_id: UUID


def _replay(attempt: MessageRequest, payload_hash: str) -> dict[str, Any]:
    if attempt.payload_hash != payload_hash:
        raise ApiError(
            "IDEMPOTENCY_CONFLICT", "Этот client_request_id использован для другого запроса.", 409
        )
    if attempt.state in {"processing", "stopping", "paused"}:
        return {"user_message": serialize_message(attempt.user_message)}
    if attempt.state == "failed":
        if attempt.error_code == "PROCESSING_INTERRUPTED":
            raise interrupted_error(attempt.user_message_id)
        if attempt.error_code == "AGENT_TIMEOUT":
            raise timeout_error(attempt.user_message_id)
        code = attempt.error_code or "INTERNAL_ERROR"
        raise ApiError(
            code,
            "Предыдущая попытка завершилась ошибкой. Используйте повтор обработки сообщения.",
            AGENT_ERROR_STATUSES.get(code, 500),
            code
            in {
                "DATABASE_UNAVAILABLE",
                "SEARCH_NOT_READY",
                "SEARCH_UNAVAILABLE",
                "MODEL_UNAVAILABLE",
                "INVALID_AGENT_RESPONSE",
            },
            attempt.user_message_id,
        )
    if attempt.assistant_message is None:
        raise RuntimeError("Completed request has no assistant message.")
    return {
        "user_message": serialize_message(attempt.user_message),
        "assistant_message": serialize_message(attempt.assistant_message),
    }


def _reserve(
    user_id: UUID, question: str, client_request_id: UUID, payload_hash: str, leave_action=None
) -> PendingMessage | dict[str, Any]:
    with db.session.begin():
        existing = db.session.scalar(
            select(MessageRequest).where(
                MessageRequest.user_id == user_id,
                MessageRequest.client_request_id == client_request_id,
            )
        )
        if existing is not None:
            return _replay(existing, payload_hash)

        message = Message(
            user_id=user_id,
            role="user",
            content=question,
            status="processing",
            leave_action=leave_action,
        )
        attempt = MessageRequest(
            user_id=user_id,
            client_request_id=client_request_id,
            payload_hash=payload_hash,
            user_message=message,
            state="processing",
        )
        db.session.add_all([message, attempt])
        db.session.flush()
        pending = PendingMessage(attempt.id, message.id)
    return pending


def _finish(pending: PendingMessage, result: AgentAnswer) -> dict[str, Any]:
    response = None
    failure = interrupted_error(pending.message_id)
    with db.session.begin():
        attempt = db.session.get(MessageRequest, pending.attempt_id, with_for_update=True)
        if attempt is None:
            raise ApiError("REQUEST_IN_PROGRESS", "Состояние обработки изменилось.", 409)
        if attempt.state == "stopping":
            attempt.state = "paused"
            attempt.user_message.status = "paused"
            return {"user_message": serialize_message(attempt.user_message)}
        if attempt.state == "processing" and processing_expired(attempt):
            attempt.state = "failed"
            attempt.error_code = "AGENT_TIMEOUT"
            attempt.user_message.status = "failed"

        if attempt.state == "failed" and attempt.error_code in {
            "PROCESSING_INTERRUPTED",
            "AGENT_TIMEOUT",
        }:
            # Commit the failed state before raising; never save a late answer.
            if attempt.error_code == "AGENT_TIMEOUT":
                failure = timeout_error(pending.message_id)
        elif attempt.state != "processing":
            raise ApiError("REQUEST_IN_PROGRESS", "Состояние обработки изменилось.", 409)
        else:
            question = attempt.user_message
            finished_at = utc_now()
            answer = Message(
                user_id=question.user_id,
                role="assistant",
                content=result.content,
                status=result.status,
                created_at=finished_at,
                answer_details={
                    "processing_seconds": max(0, int((finished_at - attempt.created_at).total_seconds())),
                    "tasks": [t.model_dump() for t in result.task_results],
                },
                reply_to_id=question.id,
                leave_action=(
                    {"kind": "draft_preview", "draft_id": result.leave_draft_id}
                    if result.leave_draft_id
                    else {"kind": "draft_list"}
                    if result.show_leave_drafts
                    else None
                ),
                sources=[MessageSource(**source.model_dump()) for source in result.sources],
            )
            question.status = "completed"
            attempt.state = "completed"
            attempt.assistant_message = answer
            db.session.add(answer)
            db.session.flush()
            response = {
                "user_message": serialize_message(question),
                "assistant_message": serialize_message(answer),
            }
    if response is None:
        raise failure
    return response


def _mark_failed(pending: PendingMessage, code: str) -> str:
    saved_code = code
    try:
        with db.session.begin():
            attempt = db.session.get(MessageRequest, pending.attempt_id, with_for_update=True)
            if attempt is not None and attempt.state == "processing":
                attempt.state = "failed"
                attempt.error_code = code
                attempt.user_message.status = "failed"
            elif attempt is not None and attempt.state == "stopping":
                attempt.state = "paused"
                attempt.user_message.status = "paused"
            elif attempt is not None and attempt.state == "failed":
                saved_code = attempt.error_code or code
    except SQLAlchemyError:
        current_app.logger.exception(
            "Could not save failure; request_id=%s", getattr(g, "request_id", "background")
        )
    return saved_code


def _reserve_retry(
    user_id: UUID, message_id: UUID, client_request_id: UUID, payload_hash: str
) -> PendingMessage | dict[str, Any]:
    with db.session.begin():
        question = db.session.scalar(
            select(Message)
            .where(Message.id == message_id, Message.user_id == user_id)
            .with_for_update()
        )
        if question is None:
            raise ApiError("MESSAGE_NOT_FOUND", "Сообщение не найдено.", 404)

        existing = db.session.scalar(
            select(MessageRequest).where(
                MessageRequest.user_id == user_id,
                MessageRequest.client_request_id == client_request_id,
            )
        )
        if existing is not None:
            if existing.user_message_id != message_id:
                raise ApiError(
                    "IDEMPOTENCY_CONFLICT",
                    "Этот client_request_id использован для другого запроса.",
                    409,
                    user_message_id=message_id,
                )
            return _replay(existing, payload_hash)

        failed_attempt = db.session.scalar(
            select(MessageRequest.id)
            .where(
                MessageRequest.user_id == user_id,
                MessageRequest.user_message_id == message_id,
                MessageRequest.state == "failed",
                MessageRequest.error_code.is_not(None),
            )
            .limit(1)
        )
        if question.role != "user" or question.status != "failed" or failed_attempt is None:
            raise ApiError(
                "RETRY_NOT_ALLOWED",
                "Повтор разрешён только для вопроса после технического сбоя.",
                409,
                user_message_id=message_id,
            )

        question.status = "processing"
        attempt = MessageRequest(
            user_id=user_id,
            client_request_id=client_request_id,
            payload_hash=payload_hash,
            user_message=question,
            state="processing",
        )
        db.session.add(attempt)
        db.session.flush()
        pending = PendingMessage(attempt.id, question.id)
    return pending


def _reserve_with_conflict_retry(
    reserve: Callable[[], PendingMessage | dict[str, Any]],
) -> PendingMessage | dict[str, Any]:
    try:
        return reserve()
    except IntegrityError as error:
        # A concurrent insert can win after our initial SELECT.
        # The failed transaction has rolled back; read the winner's state.
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint not in {
            "uq_requests_user_client_request",
            "uq_requests_one_active_per_message",
        }:
            raise
        return reserve()


def _process(result: PendingMessage) -> tuple[dict[str, Any], int]:
    from app.services.runs import enqueue

    enqueue(result)
    with db.session.begin():
        message = db.session.get(Message, result.message_id)
        return {"user_message": serialize_message(message)}, 202


def create_message(
    user_id: UUID, question: str, client_request_id: UUID, *, leave_action=None
) -> tuple[dict[str, Any], int]:
    recover_expired_requests(user_id)
    hash_text = (
        question if leave_action is None else json.dumps([question, leave_action], sort_keys=True)
    )
    payload_hash = sha256(hash_text.encode("utf-8")).hexdigest()
    result = _reserve_with_conflict_retry(
        lambda: _reserve(user_id, question, client_request_id, payload_hash, leave_action)
    )
    if isinstance(result, dict):
        return result, 200
    return _process(result)


def retry_message(
    user_id: UUID, message_id: UUID, client_request_id: UUID
) -> tuple[dict[str, Any], int]:
    # The prefix distinguishes retry from create's hex-only hashes while fitting
    # the existing 64-character column. The digest binds this key to the question.
    recover_expired_requests(user_id)
    payload_hash = "retry:" + sha256(message_id.bytes).hexdigest()[:58]
    result = _reserve_with_conflict_retry(
        lambda: _reserve_retry(user_id, message_id, client_request_id, payload_hash)
    )
    if isinstance(result, dict):
        return result, 200
    return _process(result)

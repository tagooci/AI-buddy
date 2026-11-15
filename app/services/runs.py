"""Durable run state and bounded background execution, independent of HTTP connections."""

from uuid import UUID

from flask import current_app
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import select

from agent.config import AgentConfig, _database_engine
from agent.execution import MAX_ANSWER_SECONDS
from agent.graph import build_graph, drive_graph
from agent.leave_store import LeaveStore
from agent.schemas import Deadline
from agent.service import Agent
from agent.tool_results import jira_for_demo_user
from agent.tools.github import read_github_for_demo_user
from app.errors import ApiError
from app.extensions import db
from app.models import MessageRequest
from app.services.answers import validate_answer
from app.services.context import get_answer_context
from contracts.agent import AgentError


def enqueue(pending):
    app = current_app._get_current_object()
    executor = app.extensions["answer_executor"]
    if not executor.submit(lambda: _worker(app, pending)):
        with db.session.begin():
            attempt = db.session.get(MessageRequest, pending.attempt_id, with_for_update=True)
            if attempt.state in {"processing", "stopping"}:
                attempt.state = "paused"
                attempt.user_message.status = "paused"


def _worker(app, pending):
    from app.services.submissions import _finish, _mark_failed

    with app.app_context():
        try:
            cfg = AgentConfig.from_env()
            dsn = cfg.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
            with PostgresSaver.from_conn_string(dsn) as saver:
                # A session advisory lock also protects against another server process resuming
                # a stale run while its old worker is still inside a provider call.
                lock_id = int.from_bytes(pending.attempt_id.bytes[:8], "big", signed=True)
                locked = saver.conn.execute(
                    "SELECT pg_try_advisory_lock(%s)", (lock_id,)
                ).fetchone()
                if not locked["pg_try_advisory_lock"]:
                    return
                question, history, reset_at = get_answer_context(pending.message_id)
                deadline = Deadline.after(min(cfg.answer_timeout, MAX_ANSWER_SECONDS))
                with db.session.begin():
                    attempt = db.session.get(MessageRequest, pending.attempt_id)
                    run_user_id = attempt.user_id
                    leave_action = attempt.user_message.leave_action
                demo_user_id = UUID(app.config["TEST_USER_ID"])
                from agent.dialogue import load_entities

                dialogue_context = load_entities(
                    _database_engine(cfg.database_url).begin,
                    run_user_id,
                    pending.message_id,
                    reset_at=reset_at,
                )
                agent = Agent(
                    cfg,
                    dialogue_context=dialogue_context,
                    user_id=run_user_id,
                    operation_id=pending.message_id,
                    trusted_leave_action=leave_action,
                    leave_store=LeaveStore(_database_engine(cfg.database_url)),
                    github_reader=lambda request, budget: read_github_for_demo_user(
                        run_user_id, demo_user_id, request, budget
                    ),
                    jira_factory=lambda budget: jira_for_demo_user(
                        run_user_id, demo_user_id, budget
                    ),
                )
                graph = build_graph(agent, saver, deadline)

                def should_pause():
                    with db.session.begin():
                        attempt = db.session.get(
                            MessageRequest, pending.attempt_id, with_for_update=True
                        )
                        if attempt.state != "processing":
                            return True
                        from app.models import utc_now

                        attempt.updated_at = utc_now()
                        return False

                answer = drive_graph(
                    graph, str(pending.attempt_id), question, history, should_pause
                )
            # Release the advisory lock before publishing a resumable state.
            if answer is not None:
                _finish(pending, validate_answer(answer))
            else:
                with db.session.begin():
                    attempt = db.session.get(
                        MessageRequest, pending.attempt_id, with_for_update=True
                    )
                    if attempt.state == "stopping":
                        attempt.state = "paused"
                        attempt.user_message.status = "paused"
        except AgentError as error:
            _mark_failed(pending, error.code)
            app.logger.warning("Agent failed code=%s run=%s", error.code, pending.attempt_id)
        except Exception:
            db.session.rollback()
            _mark_failed(pending, "INTERNAL_ERROR")
            app.logger.exception("Background run failed run=%s", pending.attempt_id)


def control_run(user_id: UUID, message_id: UUID, action: str):
    from app.models import utc_now
    from app.services.submissions import PendingMessage

    pending = None
    with db.session.begin():
        attempt = db.session.scalar(
            select(MessageRequest)
            .where(
                MessageRequest.user_id == user_id,
                MessageRequest.user_message_id == message_id,
            )
            .order_by(MessageRequest.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if attempt is None:
            raise ApiError("MESSAGE_NOT_FOUND", "Сообщение не найдено.", 404)
        if action == "stop" and attempt.state == "processing":
            attempt.state = "stopping"
            attempt.user_message.status = "stopping"
        elif action == "resume" and attempt.state == "paused":
            attempt.state = "processing"
            attempt.error_code = None
            attempt.user_message.status = "processing"
            attempt.updated_at = utc_now()
            pending = PendingMessage(attempt.id, message_id)
        from app.services.messages import serialize_message

        response = {"user_message": serialize_message(attempt.user_message)}
    if pending:
        enqueue(pending)
    return response, 202

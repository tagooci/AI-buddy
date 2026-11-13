"""Durable confirmation drafts and an at-most-once dispatch guard.

A committed 'sending' marker precedes the external POST. After a crash its outcome
is deliberately unknown; retries never issue a second POST for the same draft.
"""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, func, select, text, update
from sqlalchemy.exc import IntegrityError

from agent.schemas import AgentError

metadata = MetaData()
leave_operations = Table(
    "jira_leave_operations",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("user_id", String(36), nullable=False),
    Column("origin_id", String(36), nullable=False, unique=True),
    Column("payload", JSON, nullable=False),
    Column("binding", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("result", JSON, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("sending_at", DateTime(timezone=True), nullable=True),
)


leave_inputs = Table(
    "jira_leave_inputs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("user_id", String(36), nullable=False),
    Column("snapshot", JSON, nullable=False),
)


def binding(tools):
    c = tools.config
    value = [
        tools.client.config.base_url,
        tools.client.config.email,
        c.service_desk_id,
        c.request_type_id,
        c.manager_account_id,
        c.kind_field,
        c.start_field,
        c.end_field,
        c.manager_field,
    ]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


class LeaveStore:
    def __init__(self, engine):
        self.engine = engine

    def draft(self, user_id, origin_id, payload, config_binding):
        values = dict(
            id=uuid4().hex,
            user_id=str(user_id),
            origin_id=str(origin_id),
            payload=payload,
            binding=config_binding,
            state="draft",
            result=None,
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(leave_operations.insert().values(**values))
        except IntegrityError:
            with self.engine.connect() as conn:
                row = (
                    conn.execute(
                        select(leave_operations).where(
                            leave_operations.c.origin_id == str(origin_id),
                            leave_operations.c.user_id == str(user_id),
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if row is None:
                raise
            values = dict(row)
        return values

    def load(self, user_id, draft_id):
        with self.engine.connect() as conn:
            row = (
                conn.execute(
                    select(leave_operations).where(
                        leave_operations.c.id == draft_id,
                        leave_operations.c.user_id == str(user_id),
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise AgentError("LEAVE_DRAFT_NOT_FOUND", "Заявка для подтверждения не найдена.")
        return dict(row)

    def claim(self, user_id, draft_id):
        with self.engine.begin() as conn:
            result = conn.execute(
                update(leave_operations)
                .where(
                    leave_operations.c.id == draft_id,
                    leave_operations.c.user_id == str(user_id),
                    leave_operations.c.state == "draft",
                )
                .values(state="sending", sending_at=datetime.now(UTC))
            )
            return result.rowcount == 1

    def finish(self, user_id, draft_id, result):
        with self.engine.begin() as conn:
            conn.execute(
                update(leave_operations)
                .where(
                    leave_operations.c.id == draft_id,
                    leave_operations.c.user_id == str(user_id),
                    leave_operations.c.state == "sending",
                )
                .values(state="succeeded", result=result)
            )

    def cancel(self, user_id, draft_id):
        with self.engine.begin() as conn:
            conn.execute(
                update(leave_operations)
                .where(
                    leave_operations.c.id == draft_id,
                    leave_operations.c.user_id == str(user_id),
                    leave_operations.c.state == "draft",
                )
                .values(state="cancelled")
            )
        return self.load(user_id, draft_id)

    def delete(self, user_id, draft_id):
        # Keep the operation tombstone so an old confirmation can never send it.
        with self.engine.begin() as conn:
            conn.execute(
                update(leave_operations)
                .where(
                    leave_operations.c.id == draft_id,
                    leave_operations.c.user_id == str(user_id),
                    leave_operations.c.state.in_(["draft", "cancelled", "collecting"]),
                )
                .values(state="deleted", payload={}, result=None)
            )
        return self.load(user_id, draft_id)

    def delete_all(self, user_id, operation_id):
        # Commit the removal and its result together. A resumed graph must not
        # delete drafts created after the original bulk-removal operation.
        try:
            with self.engine.begin() as conn:
                previous = conn.execute(
                    select(leave_operations.c.result).where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.origin_id == str(operation_id),
                        leave_operations.c.state == "delete_batch",
                    )
                ).scalar_one_or_none()
                if previous is not None:
                    return previous["deleted_count"]
                result = conn.execute(
                    update(leave_operations)
                    .where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.state.in_(["draft", "cancelled", "collecting"]),
                    )
                    .values(state="deleted", payload={}, result=None)
                )
                count = result.rowcount
                conn.execute(
                    leave_operations.insert().values(
                        id=uuid4().hex,
                        user_id=str(user_id),
                        origin_id=str(operation_id),
                        payload={},
                        binding="local-delete",
                        state="delete_batch",
                        result={"deleted_count": count},
                    )
                )
                return count
        except IntegrityError:
            # Another worker completed this exact operation; the transaction above
            # rolled back including its attempted deletions.
            with self.engine.connect() as conn:
                result = conn.execute(
                    select(leave_operations.c.result).where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.origin_id == str(operation_id),
                        leave_operations.c.state == "delete_batch",
                    )
                ).scalar_one_or_none()
            if result is None:
                raise
            return result["deleted_count"]

    def rename(self, user_id, draft_id, summary):
        from agent.tools.jira import _string

        _string(summary, "название", 255)
        if "\n" in summary or "\r" in summary:
            raise AgentError("INVALID_REQUEST", "Название должно быть одной строкой.")
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.id == draft_id,
                        leave_operations.c.user_id == str(user_id),
                    )
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise AgentError("LEAVE_DRAFT_NOT_FOUND", "Черновик не найден.")
            if row["state"] != "draft":
                raise AgentError(
                    "LEAVE_DRAFT_LOCKED", "Можно редактировать только неотправленный черновик."
                )
            payload = dict(row["payload"], summary=summary.strip())
            conn.execute(
                update(leave_operations)
                .where(leave_operations.c.id == draft_id)
                .values(payload=payload)
            )
        return {"state": "draft", "summary": payload["summary"]}

    def edit(self, user_id, draft_id, payload, kind_label):
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.id == draft_id,
                        leave_operations.c.user_id == str(user_id),
                    )
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise AgentError("LEAVE_DRAFT_NOT_FOUND", "Черновик не найден.")
            if row["state"] != "draft":
                raise AgentError(
                    "LEAVE_DRAFT_LOCKED", "Редактирование доступно только до отправки."
                )
            conn.execute(
                update(leave_operations)
                .where(leave_operations.c.id == draft_id)
                .values(payload=payload, result={"kind_label": kind_label})
            )
        return {"state": "draft", "summary": payload["summary"]}

    def resume_latest(self, user_id):
        from sqlalchemy import String, cast

        from app.models import Message

        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(leave_operations)
                    .outerjoin(Message, cast(Message.id, String) == leave_operations.c.origin_id)
                    .where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.state.in_(["draft", "cancelled", "collecting"]),
                    )
                    .order_by(leave_operations.c.created_at.desc(), leave_operations.c.id.desc())
                    .limit(1)
                    .with_for_update(of=leave_operations)
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            conn.execute(
                update(leave_operations)
                .where(leave_operations.c.id == row["id"])
                .values(state="collecting" if row["state"] == "collecting" else "draft")
            )
            return dict(row)

    def collecting(self, user_id):
        with self.engine.connect() as conn:
            row = (
                conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.state == "collecting",
                    )
                    .order_by(leave_operations.c.created_at.desc(), leave_operations.c.id.desc())
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )
        return dict(row) if row else None

    def collect(self, user_id, operation_id, values, config_binding, fresh=False):
        with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                import hashlib

                lock = int.from_bytes(
                    hashlib.sha256(str(user_id).encode()).digest()[:8], "big", signed=True
                )
                conn.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
            event = (
                conn.execute(
                    select(leave_inputs).where(
                        leave_inputs.c.id == str(operation_id),
                        leave_inputs.c.user_id == str(user_id),
                    )
                )
                .mappings()
                .one_or_none()
            )
            if event:
                return event["snapshot"]
            row = (
                None
                if fresh
                else conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.state == "collecting",
                    )
                    .order_by(leave_operations.c.created_at.desc(), leave_operations.c.id.desc())
                    .limit(1)
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                row = dict(
                    id=uuid4().hex,
                    user_id=str(user_id),
                    origin_id=str(operation_id),
                    state="collecting",
                    payload={},
                    binding=config_binding,
                    result=None,
                )
                conn.execute(leave_operations.insert().values(**row))
            if row["binding"] != config_binding:
                raise AgentError(
                    "JIRA_CONFIGURATION_ERROR", "Настройки Jira изменились. Начните новую заявку."
                )
            payload = dict(row["payload"])
            payload.update({k: v for k, v in values.items() if v.strip()})
            conn.execute(
                update(leave_operations)
                .where(leave_operations.c.id == row["id"])
                .values(payload=payload)
            )
            snapshot = dict(id=row["id"], payload=payload)
            conn.execute(
                leave_inputs.insert().values(
                    id=str(operation_id), user_id=str(user_id), snapshot=snapshot
                )
            )
            return snapshot

    def finalize(self, user_id, snapshot, payload):
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.id == snapshot["id"],
                        leave_operations.c.user_id == str(user_id),
                    )
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            if row["state"] == "collecting" and row["payload"] == snapshot["payload"]:
                conn.execute(
                    update(leave_operations)
                    .where(leave_operations.c.id == row["id"])
                    .values(payload=payload, state="draft")
                )
            elif row["state"] != "draft" or row["payload"] != payload:
                raise AgentError("LEAVE_DRAFT_CHANGED", "Черновик изменился. Откройте его снова.")
        return self.load(user_id, snapshot["id"])

    def uncertain(self, user_id):
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(leave_operations)
                    .where(
                        leave_operations.c.user_id == str(user_id),
                        leave_operations.c.state == "sending",
                    )
                    .order_by(leave_operations.c.created_at.desc())
                ).mappings()
            ]

    def rejected(self, user_id, draft_id):
        with self.engine.begin() as conn:
            conn.execute(
                update(leave_operations)
                .where(
                    leave_operations.c.id == draft_id,
                    leave_operations.c.user_id == str(user_id),
                    leave_operations.c.state == "sending",
                )
                .values(state="draft", sending_at=None)
            )

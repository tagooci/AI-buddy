from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agent.leave_store import leave_inputs, leave_operations
from app.extensions import db

# Include the standalone workflow table in Alembic metadata.
leave_operations.to_metadata(db.metadata)
leave_inputs.to_metadata(db.metadata)


def utc_now() -> datetime:
    return datetime.now(UTC)


class Document(db.Model):
    __tablename__ = "documents"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    path: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)

    chunks: Mapped[list[Chunk]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )


class Chunk(db.Model):
    __tablename__ = "chunks"
    __table_args__ = (Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    section: Mapped[str] = mapped_column(Text)
    # A parent section is represented by another chunk; root sections have no parent.
    parent_section_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("chunks.id", ondelete="SET NULL"), index=True
    )
    content: Mapped[str] = mapped_column(Text)
    # Fix the dimension and add a vector index after choosing the embedding model.
    embedding: Mapped[list[float] | None] = mapped_column(VECTOR())
    search_vector: Mapped[str | None] = mapped_column(TSVECTOR)

    document: Mapped[Document] = relationship(back_populates="chunks")
    parent_section: Mapped[Chunk | None] = relationship(remote_side="Chunk.id")


class AgentContextReset(db.Model):
    __tablename__ = "agent_context_resets"

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    reset_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Message(db.Model):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "(role = 'user' AND status IN ('processing', 'paused', 'stopping', 'completed', 'failed')) OR "
            "(role = 'assistant' AND status IN "
            "('answered', 'needs_clarification', 'insufficient_context'))",
            name="ck_messages_role_status",
        ),
        Index("ix_messages_user_created_id", "user_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    answer_details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    leave_action: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(32))
    reply_to_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )

    reply_to: Mapped[Message | None] = relationship(remote_side="Message.id")
    sources: Mapped[list[MessageSource]] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True
    )


class MessageSource(db.Model):
    __tablename__ = "message_sources"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    message_id: Mapped[UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    # Snapshot fields intentionally have no FK to the changing search index.
    title: Mapped[str] = mapped_column(Text)
    document_path: Mapped[str] = mapped_column(Text)
    section: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    quote: Mapped[str] = mapped_column(Text)

    message: Mapped[Message] = relationship(back_populates="sources")


class MessageRequest(db.Model):
    __tablename__ = "message_requests"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id", name="uq_requests_user_client_request"),
        CheckConstraint(
            "state IN ('processing', 'paused', 'stopping', 'completed', 'failed')",
            name="ck_requests_state",
        ),
        Index(
            "uq_requests_one_active_per_message",
            "user_message_id",
            unique=True,
            postgresql_where=text("state IN ('processing', 'stopping', 'paused')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    client_request_id: Mapped[UUID] = mapped_column(Uuid)
    payload_hash: Mapped[str] = mapped_column(String(64))
    user_message_id: Mapped[UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    assistant_message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), index=True
    )
    state: Mapped[str] = mapped_column(String(16), default="processing")
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now(), onupdate=utc_now
    )

    user_message: Mapped[Message] = relationship(foreign_keys=[user_message_id])
    assistant_message: Mapped[Message | None] = relationship(foreign_keys=[assistant_message_id])


class AdaptationTask(db.Model):
    __tablename__ = "adaptation_tasks"
    __table_args__ = (
        CheckConstraint("audience IN ('intern', 'mentor')", name="ck_adaptation_tasks_audience"),
        CheckConstraint("stage BETWEEN 0 AND 5", name="ck_adaptation_tasks_stage"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    audience: Mapped[str] = mapped_column(String(16))
    stage: Mapped[int] = mapped_column()
    position: Mapped[int] = mapped_column()
    track: Mapped[str] = mapped_column(String(16), default="adaptation", server_default="adaptation")


class AdaptationProfile(db.Model):
    __tablename__ = "adaptation_profiles"
    __table_args__ = (
        CheckConstraint("audience IN ('intern', 'mentor')", name="ck_adaptation_profiles_audience"),
        CheckConstraint("unlocked_stage BETWEEN 0 AND 4", name="ck_adaptation_profiles_stage"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    audience: Mapped[str] = mapped_column(String(16))
    started_on: Mapped[date] = mapped_column(Date)
    unlocked_stage: Mapped[int] = mapped_column(default=0, server_default="0")
    first_week_reopened: Mapped[bool] = mapped_column(default=False, server_default="false")


class AdaptationCompletion(db.Model):
    __tablename__ = "adaptation_completions"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("adaptation_profiles.user_id", ondelete="CASCADE"), primary_key=True
    )
    task_id: Mapped[str] = mapped_column(
        ForeignKey("adaptation_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    completed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

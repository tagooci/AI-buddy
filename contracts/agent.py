"""Shared data types for answer(question, history) -> AgentAnswer."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class HistoryMessage(BaseModel):
    """A previous message, without duplicating the current question."""

    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["user", "assistant"]
    content: str


class AgentSource(BaseModel):
    """Internal source snapshot; the HTTP API exposes only title, section and url."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str
    document_path: str
    section: str
    url: str
    version: str
    quote: str


class AgentAnswer(BaseModel):
    """Successful agent result, including clarification or insufficient context."""

    model_config = ConfigDict(extra="forbid", strict=True)

    content: str
    status: Literal["answered", "needs_clarification", "insufficient_context"]
    sources: list[AgentSource]

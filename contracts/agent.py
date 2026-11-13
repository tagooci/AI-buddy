"""Shared data types for answer(question, history) -> AgentAnswer."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentError(RuntimeError):
    """Agent failure independent of Flask and HTTP; app maps code to its API response."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class HistoryMessage(BaseModel):
    """A previous message, without duplicating the current question."""

    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["user", "assistant"]
    content: str


class AgentSource(BaseModel):
    """Source snapshot; url is an HTTP(S) URL or a local file URI."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str
    document_path: str
    section: str
    url: str
    version: str
    quote: str


class TaskResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str
    state: Literal["complete", "needs_input", "unavailable", "insufficient"]
    content: str
    error_code: str | None = None
    retryable: bool = False


class AgentAnswer(BaseModel):
    """Successful document or conversation result, including clarification or insufficient context."""

    model_config = ConfigDict(extra="forbid", strict=True)

    content: str
    status: Literal["answered", "needs_clarification", "insufficient_context"]
    sources: list[AgentSource]
    # Set by trusted graph code, never by the model; not exposed in the HTTP response.
    basis: Literal["documents", "conversation", "tools"] = "documents"
    # Trusted graph metadata; never supplied by answer generation.
    show_leave_drafts: bool = False
    leave_draft_id: str | None = None
    task_results: list[TaskResult] = Field(default_factory=list)

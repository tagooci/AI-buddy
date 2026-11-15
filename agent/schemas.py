"""Internal search types. Public answer types come from contracts.agent."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.engine import Connection

from contracts.agent import AgentAnswer, AgentError, AgentSource, HistoryMessage

__all__ = [
    "AgentAnswer",
    "AgentSource",
    "HistoryMessage",
    "AgentError",
    "Deadline",
    "SearchCandidate",
    "SourceDocument",
    "ParsedChunk",
    "PreparedQuery",
    "GenerationResult",
    "ConnectionFactory",
]

ConnectionFactory = Callable[[], AbstractContextManager[Connection]]


@dataclass(frozen=True)
class Deadline:
    expires_at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(monotonic() + seconds)

    def remaining(self, maximum: float | None = None) -> float:
        remaining = self.expires_at - monotonic()
        if remaining <= 0:
            raise AgentError("AGENT_TIMEOUT", "Истекло время обработки вопроса.", retryable=True)
        return min(remaining, maximum) if maximum is not None else remaining


@dataclass(frozen=True)
class SourceDocument:
    path: str
    title: str
    url: str
    content: str
    version: str


@dataclass(frozen=True)
class ParsedChunk:
    id: UUID
    document_id: UUID
    section: str
    content: str
    parent_section_id: UUID | None
    searchable: bool = True


@dataclass(frozen=True)
class SearchCandidate:
    id: UUID
    document_id: UUID
    title: str
    document_path: str
    section: str
    content: str
    url: str
    version: str
    parent_section_id: UUID | None = None
    score: float = 0.0
    rerank_score: float | None = None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class JiraRequest(StrictModel):
    action: Literal["my_tasks", "task", "comments", "boards", "board", "board_tasks", "myself"] = (
        "my_tasks"
    )
    issue_key: str = Field(default="", max_length=100)
    board_id: int | None = Field(default=None, ge=1)
    board_name: str = Field(default="", max_length=255)
    include_done: bool = False
    limit: int = Field(default=20, ge=1, le=50)
    start_at: int = Field(default=0, ge=0)


class LeaveRequest(StrictModel):
    action: Literal[
        "fields",
        "draft",
        "request",
        "approvals",
        "comments",
        "confirm",
        "cancel",
        "my_requests",
        "drafts",
        "resume_draft",
        "delete_drafts",
        "count",
        "latest",
        "search",
        "refusal",
        "revise_refused",
        "recover",
    ] = "fields"
    issue_key: str = Field(default="", max_length=100)
    summary: str = Field(default="", max_length=255)
    kind: str = Field(default="", max_length=255)
    starts_at: str = Field(default="", max_length=100)
    ends_at: str = Field(default="", max_length=100)
    confirmation_id: str = Field(default="", max_length=32)
    fresh: bool = False
    status_filter: Literal["all", "pending", "approved", "declined"] = "all"
    kind_filter: str = Field(default="", max_length=255)
    search_text: str = Field(default="", max_length=255)
    date_from: str = Field(default="", max_length=10)
    date_to: str = Field(default="", max_length=10)
    date_field: Literal["created", "absence"] = "absence"
    start_at: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)


class GitHubRequest(StrictModel):
    checks: bool = False
    failed_checks_only: bool = False
    action: Literal["latest", "list", "attention"] = "latest"
    repository: str = Field(default="", max_length=255)
    number: int | None = Field(default=None, ge=1, le=2_147_483_647)


ToolName = Literal[
    "get_my_team", "read_jira", "search_documents", "read_conversation",
    "manage_leave", "read_onboarding", "read_github",
]


class PlannedRead(StrictModel):
    github: GitHubRequest | None = None
    tool: ToolName | None = None
    jira: JiraRequest | None = None
    search_query: str = Field(default="", max_length=2000)


class RequestTask(PlannedRead):
    mode: Literal["read", "synthesize"] = "read"
    depends_on: list[int] = Field(default_factory=list, max_length=5)
    response_kind: Literal["facts", "list"] = "facts"
    question: str = Field(min_length=1, max_length=2000)
    required_facts: list[str] = Field(min_length=1, max_length=8)


class UnderstoodRequest(PlannedRead):
    response_kind: Literal["facts", "list"] = "facts"
    question: str = Field(min_length=1, max_length=2000)
    required_facts: list[str] = Field(min_length=1, max_length=8)
    tasks: list[RequestTask] = Field(default_factory=list, max_length=6)
    needs_clarification: bool = False
    clarification: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_dependencies(self):
        for index, task in enumerate(self.tasks):
            if task.mode == "synthesize" and not task.depends_on:
                raise ValueError("Synthesis requires evidence from earlier tasks.")
            if len(set(task.depends_on)) != len(task.depends_on) or any(
                dependency < 0 or dependency >= index for dependency in task.depends_on
            ):
                raise ValueError("Task dependencies must reference distinct earlier task indexes.")
        return self


class ToolSelection(StrictModel):
    github: GitHubRequest = Field(default_factory=GitHubRequest)
    search_query: str = Field(default="", max_length=2000)
    tool: ToolName
    jira: JiraRequest = Field(default_factory=JiraRequest)
    needs_clarification: bool = False
    clarification: str = Field(default="", max_length=1000)


class EvidenceReview(StrictModel):
    verdict: Literal["sufficient", "wrong_source", "insufficient", "ambiguous"]
    reason: str = Field(min_length=1, max_length=1500)
    clarification: str = Field(default="", max_length=1000)


class SearchQuery(StrictModel):
    query: str = Field(min_length=1, max_length=2000)


class PreparedQuery(StrictModel):
    github: GitHubRequest = Field(default_factory=GitHubRequest)
    leave: LeaveRequest = Field(default_factory=LeaveRequest)
    intent: Literal["documents", "conversation", "team", "jira", "leave", "onboarding", "synthesis", "github"] = "documents"
    jira: JiraRequest = Field(default_factory=JiraRequest)
    query: str = Field(min_length=1, max_length=2000)
    needs_clarification: bool = False
    clarification: str = Field(default="", max_length=1000)


class GenerationResult(StrictModel):
    content: str = Field(min_length=1, max_length=20000)
    status: Literal["answered", "needs_clarification", "insufficient_context"]
    source_ids: list[str] = Field(default_factory=list, max_length=20)


def validate_vector(values: object, dimensions: int) -> list[float]:
    if not isinstance(values, list) or len(values) != dimensions:
        raise ValueError(f"Expected an embedding with {dimensions} dimensions.")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        raise ValueError("Embedding must contain numbers.")
    result = [float(v) for v in values]
    if not all(isfinite(v) for v in result) or not any(v != 0 for v in result):
        raise ValueError("Embedding must be finite and nonzero.")
    return result

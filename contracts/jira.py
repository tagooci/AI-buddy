"""JSON-serializable results of standalone Jira tools."""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class JiraModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class JiraUser(JiraModel):
    account_id: str
    name: str


class JiraBoard(JiraModel):
    id: int
    name: str
    type: str
    project_key: str | None = None


class JiraTaskRef(JiraModel):
    key: str
    summary: str
    url: str
    status: str | None = None


class JiraTask(JiraTaskRef):
    id: str
    status_category: str | None = None
    issue_type: str | None = None
    priority: str | None = None
    assignee: JiraUser | None = None
    project_key: str | None = None
    due_date: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    description: str | None = None
    labels: list[str] = Field(default_factory=list)
    parent: JiraTaskRef | None = None
    subtasks: list[JiraTaskRef] = Field(default_factory=list)


class JiraComment(JiraModel):
    id: str
    author: JiraUser | None = None
    text: str
    created_at: str
    updated_at: str


class JiraPage(JiraModel, Generic[T]):
    """One page, never an implied complete list. Reuse the same filters on continuation."""

    items: list[T]
    has_more: bool
    next_page_token: str | None = None
    next_start_at: int | None = None
    total: int | None = None

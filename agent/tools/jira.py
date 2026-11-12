"""Standalone read-only Jira tools; no Flask, LLM or LangGraph dependency.

Example (the caller loads dotenv explicitly):
    tools = JiraTools.from_env()
    page = tools.get_my_tasks()
    data = page.model_dump(mode="json")

"My" means JIRA_ACCOUNT_ID, or the token owner if not configured. Bind that
mapping in trusted application code before using this with multiple users.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, TypeVar

from pydantic import ValidationError

from agent.clients.jira import JiraClient, JiraConfig, JiraError
from contracts.jira import (
    JiraBoard,
    JiraComment,
    JiraPage,
    JiraTask,
    JiraTaskRef,
    JiraUser,
)

T = TypeVar("T")
SUMMARY_FIELDS = "summary,status,issuetype,priority,assignee,project,duedate,created,updated,parent"
DETAIL_FIELDS = SUMMARY_FIELDS + ",description,labels,subtasks"


def _invalid_response() -> JiraError:
    return JiraError("JIRA_INVALID_RESPONSE", "Jira вернула неполные или некорректные данные.")


def _text(value: Any, depth: int = 0) -> str:
    """Extract readable text from Atlassian Document Format; never render its HTML."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if depth > 64 or not isinstance(value, dict):
        raise _invalid_response()
    kind = value.get("type")
    if kind == "text":
        if not isinstance(value.get("text"), str):
            raise _invalid_response()
        return value["text"]
    attrs = value.get("attrs") or {}
    if kind == "hardBreak":
        return "\n"
    if kind == "mention":
        return attrs.get("text") or attrs.get("id") or ""
    if kind in {"inlineCard", "blockCard"}:
        return attrs.get("url", "")
    if kind == "emoji":
        return attrs.get("text") or attrs.get("shortName") or ""
    children = value.get("content", [])
    if not isinstance(children, list):
        raise _invalid_response()
    text = "".join(_text(child, depth + 1) for child in children)
    if kind in {"paragraph", "heading", "codeBlock", "blockquote", "listItem", "tableRow"}:
        text = text.rstrip("\n") + "\n"
    elif kind in {"tableCell", "tableHeader"}:
        text = text.rstrip("\n") + "\t"
    return text


def _integer(value: int, name: str, minimum: int, maximum: int | None = None) -> None:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise JiraError("JIRA_INVALID_REQUEST", f"Некорректный параметр {name}.")


def _string(value: str, name: str, maximum: int = 10000) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(c) < 32 and c not in "\n\t" for c in value)
    ):
        raise JiraError("JIRA_INVALID_REQUEST", f"Некорректный параметр {name}.")


def _key(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*-[1-9][0-9]*|[1-9][0-9]*", value
    ):
        raise JiraError(
            "JIRA_INVALID_REQUEST", "Нужен ключ задачи, например SCRUM-1, или числовой ID."
        )


class JiraTools:
    def __init__(self, client: JiraClient) -> None:
        self.client = client

    @classmethod
    def from_env(cls) -> JiraTools:
        return cls(JiraClient(JiraConfig.from_env()))

    @staticmethod
    def _parse(parse: Callable[[], T]) -> T:
        try:
            return parse()
        except (KeyError, TypeError, AttributeError, ValidationError):
            raise _invalid_response() from None

    @staticmethod
    def _user(raw: dict | None) -> JiraUser | None:
        if raw is None:
            return None
        return JiraUser(account_id=raw["accountId"], name=raw["displayName"])

    @staticmethod
    def _board(raw: dict) -> JiraBoard:
        return JiraBoard(
            id=raw["id"],
            name=raw["name"],
            type=raw["type"],
            project_key=(raw.get("location") or {}).get("projectKey"),
        )

    def _ref(self, raw: dict) -> JiraTaskRef:
        fields = raw["fields"]
        key = raw["key"]
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-[1-9][0-9]*", key):
            raise _invalid_response()
        return JiraTaskRef(
            key=key,
            summary=fields["summary"],
            status=(fields.get("status") or {}).get("name"),
            url=self.client.config.base_url.rstrip("/") + "/browse/" + key,
        )

    def _task(self, raw: dict) -> JiraTask:
        fields = raw["fields"]
        ref = self._ref(raw)
        if ref.status is None:
            raise _invalid_response()
        return JiraTask(
            **ref.model_dump(),
            id=raw["id"],
            status_category=(fields["status"].get("statusCategory") or {}).get("key"),
            issue_type=(fields.get("issuetype") or {}).get("name"),
            priority=(fields.get("priority") or {}).get("name"),
            assignee=self._user(fields.get("assignee")),
            project_key=(fields.get("project") or {}).get("key"),
            due_date=fields.get("duedate"),
            created_at=fields.get("created"),
            updated_at=fields.get("updated"),
            description=_text(fields["description"]).strip() if "description" in fields else None,
            labels=fields.get("labels", []),
            parent=self._ref(fields["parent"]) if fields.get("parent") else None,
            subtasks=[self._ref(child) for child in fields.get("subtasks", [])],
        )

    def _cursor_page(self, raw: dict, current: str | None) -> JiraPage[JiraTask]:
        def parse():
            token = raw.get("nextPageToken") or None
            last = raw.get("isLast")
            if (last is not None and type(last) is not bool) or (
                token is not None and (not isinstance(token, str) or token == current)
            ):
                raise _invalid_response()
            if last is False and token is None:
                raise _invalid_response()
            if last is True and token is not None:
                raise _invalid_response()
            if last is None and token is None:
                raise _invalid_response()
            if not isinstance(raw["issues"], list):
                raise _invalid_response()
            return JiraPage[JiraTask](
                items=[self._task(item) for item in raw["issues"]],
                has_more=token is not None,
                next_page_token=token,
            )

        return self._parse(parse)

    def _offset_page(
        self,
        raw: dict,
        *,
        key: str,
        start_at: int,
        parse: Callable[[dict], T],
    ) -> JiraPage[T]:
        def build():
            rows = raw[key]
            if not isinstance(rows, list):
                raise _invalid_response()
            total = raw.get("total")
            offset = raw["startAt"]
            last = raw.get("isLast")
            if (
                type(offset) is not int
                or offset != start_at
                or (total is not None and (type(total) is not int or total < 0))
                or (last is not None and type(last) is not bool)
                or (total is None and last is None)
            ):
                raise _invalid_response()
            next_offset = offset + len(rows)
            more = not last if last is not None else next_offset < total
            if more and not rows:
                raise _invalid_response()
            return JiraPage(
                items=[parse(row) for row in rows],
                has_more=more,
                next_start_at=next_offset if more else None,
                total=total,
            )

        return self._parse(build)

    def get_myself(self) -> JiraUser:
        """Identify the credential owner, useful for testing the account mapping."""
        raw = self.client.myself()
        return self._parse(lambda: JiraUser(account_id=raw["accountId"], name=raw["displayName"]))

    def list_boards(
        self,
        *,
        name: str | None = None,
        start_at: int = 0,
        limit: int = 50,
    ) -> JiraPage[JiraBoard]:
        _integer(start_at, "start_at", 0)
        _integer(limit, "limit", 1, 100)
        if name is not None:
            _string(name, "name", 255)
        raw = self.client.boards(start_at=start_at, limit=limit, name=name)
        return self._offset_page(raw, key="values", start_at=start_at, parse=self._board)

    def get_board(self, board_id: int) -> JiraBoard:
        _integer(board_id, "board_id", 1)
        raw = self.client.board(board_id)
        return self._parse(lambda: self._board(raw))

    def search_tasks(
        self,
        jql: str,
        *,
        board_id: int | None = None,
        limit: int = 50,
        next_page_token: str | None = None,
    ) -> JiraPage[JiraTask]:
        """Read any tasks permitted to the token owner. JQL is not restricted to 'my'.

        board_id explicitly limits the search to a board; None searches the site.
        The caller must preserve JQL and board_id when requesting the next page.
        """
        _string(jql, "jql")
        _integer(limit, "limit", 1, 100)
        if board_id is not None:
            _integer(board_id, "board_id", 1)
        if next_page_token is not None:
            _string(next_page_token, "next_page_token")
        raw = self.client.issues(
            jql=jql,
            fields=SUMMARY_FIELDS,
            board_id=board_id,
            limit=limit,
            next_page_token=next_page_token,
        )
        return self._cursor_page(raw, next_page_token)

    def get_board_tasks(
        self,
        board_id: int,
        *,
        limit: int = 50,
        next_page_token: str | None = None,
    ) -> JiraPage[JiraTask]:
        """All visible tasks on this board, including completed tasks and other assignees."""
        _integer(board_id, "board_id", 1)
        return self.search_tasks(
            "ORDER BY Rank ASC",
            board_id=board_id,
            limit=limit,
            next_page_token=next_page_token,
        )

    def get_my_tasks(
        self,
        *,
        include_done: bool = False,
        board_id: int | None = None,
        limit: int = 50,
        next_page_token: str | None = None,
    ) -> JiraPage[JiraTask]:
        """Assigned tasks, including assigned subtasks; unfinished by default.

        Use the configured board unless explicitly overridden. Without a board
        configuration, search across the site. No extra filtering by issue type.
        """
        if type(include_done) is not bool:
            raise JiraError("JIRA_INVALID_REQUEST", "include_done должен быть boolean.")
        board_id = board_id if board_id is not None else self.client.config.board_id
        account_id = self.client.config.account_id
        assignee = json.dumps(account_id) if account_id else "currentUser()"
        jql = f"assignee = {assignee}"
        if not include_done:
            jql += ' AND statusCategory != "Done"'
        jql += (
            " ORDER BY Rank ASC"
            if board_id is not None
            else " ORDER BY priority DESC, updated DESC"
        )
        return self.search_tasks(
            jql,
            board_id=board_id,
            limit=limit,
            next_page_token=next_page_token,
        )

    def get_task(self, issue_key: str) -> JiraTask:
        """Detailed task, including description, parent and subtask references."""
        _key(issue_key)
        raw = self.client.issue(issue_key, DETAIL_FIELDS)
        return self._parse(lambda: self._task(raw))

    def get_comments(
        self,
        issue_key: str,
        *,
        start_at: int = 0,
        limit: int = 50,
    ) -> JiraPage[JiraComment]:
        """Visible comments in creation order. Fetch further pages via next_start_at."""
        _key(issue_key)
        _integer(start_at, "start_at", 0)
        _integer(limit, "limit", 1, 100)
        raw = self.client.comments(issue_key, start_at=start_at, limit=limit)

        def parse(row):
            return JiraComment(
                id=row["id"],
                author=self._user(row.get("author")),
                text=_text(row["body"]).strip(),
                created_at=row["created"],
                updated_at=row["updated"],
            )

        return self._offset_page(raw, key="comments", start_at=start_at, parse=parse)

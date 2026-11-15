"""Read-only tool dispatch and grounding in server-owned result records."""

import hashlib
import json
import re
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from agent.clients.jira import JiraClient, JiraConfig, JiraError
from agent.config import _database_engine
from agent.evidence import without_record_labels
from agent.schemas import AgentAnswer, AgentError, AgentSource, GenerationResult, JiraRequest
from agent.tools.jira import JiraTools
from agent.tools.onboarding import get_my_onboarding
from agent.tools.team import get_my_team


def jira_for_demo_user(user_id: UUID, demo_user_id: UUID, deadline):
    """Only the fixed demo profile may use the environment's Jira credentials.

    Replace this explicit binding with per-user credentials before adding real auth.
    """
    if user_id != demo_user_id:
        raise AgentError("JIRA_FORBIDDEN", "Jira не привязана к этому пользователю.")
    config = JiraConfig.from_env()
    return JiraTools(
        JiraClient(config, timeout_provider=lambda: deadline.remaining(config.request_timeout))
    )


def read_team(agent, deadline):
    if agent.user_id is None:
        raise AgentError("USER_CONTEXT_REQUIRED", "Не определён пользователь для чтения команды.")
    factory = agent.team_session_factory or (
        lambda: Session(_database_engine(agent.config.database_url))
    )
    teams = get_my_team(agent.user_id, session_factory=factory, deadline=deadline)
    # Empty results still carry evidence: the user has no linked team in this database.
    return [{"id": "T1", "kind": "team", "data": {"teams": teams}}]


def read_onboarding(agent, deadline):
    factory = agent.team_session_factory or (
        lambda: Session(_database_engine(agent.config.database_url))
    )
    data = get_my_onboarding(agent.user_id, session_factory=factory, deadline=deadline)
    return [{"id": "A1", "kind": "onboarding", "data": data}]


def missing_jira_argument(request: JiraRequest) -> str | None:
    if request.action in {"task", "comments"} and not request.issue_key.strip():
        return "Укажите ключ задачи Jira, например PROJECT-123."
    return None


def read_jira(agent, request: JiraRequest, deadline):
    if agent.user_id is None:
        raise AgentError("USER_CONTEXT_REQUIRED", "Не определён пользователь для чтения Jira.")
    if agent.jira_factory is None:
        raise AgentError("JIRA_CONFIGURATION_ERROR", "Jira не привязана к пользователю приложения.")
    try:
        tools = agent.jira_factory(deadline)
        deadline.remaining()
        action = request.action
        if action in {"board", "board_tasks"} and request.board_id is None:
            boards = tools.list_boards(name=request.board_name or None, limit=50)
            if len(boards.items) == 1 and not boards.has_more:
                request = request.model_copy(update={"board_id": boards.items[0].id})
            else:
                return [
                    {"id": "J1", "kind": "board_choices", "data": boards.model_dump(mode="json")}
                ]
        if action == "my_tasks":
            result = tools.get_my_tasks(
                include_done=request.include_done, board_id=request.board_id, limit=request.limit
            )
        elif action == "task":
            result = tools.get_task(request.issue_key)
        elif action == "comments":
            result = tools.get_comments(
                request.issue_key, start_at=request.start_at, limit=request.limit
            )
        elif action == "boards":
            result = tools.list_boards(start_at=request.start_at, limit=request.limit)
        elif action == "board":
            result = tools.get_board(request.board_id)
        elif action == "board_tasks":
            result = tools.get_board_tasks(request.board_id, limit=request.limit)
        else:
            result = tools.get_myself()
        deadline.remaining()
    except JiraError as error:
        raise AgentError(error.code, error.message, retryable=error.retryable) from error
    data = result.model_dump(mode="json")
    if action in {"my_tasks", "board_tasks"}:
        tokens = set()
        for _ in range(4):
            token = data.get("next_page_token")
            if not data.get("has_more") or not token or token in tokens:
                break
            tokens.add(token)
            deadline.remaining()
            try:
                page = (
                    tools.get_my_tasks(
                        include_done=request.include_done,
                        board_id=request.board_id,
                        limit=request.limit,
                        next_page_token=token,
                    )
                    if action == "my_tasks"
                    else tools.get_board_tasks(
                        request.board_id, limit=request.limit, next_page_token=token
                    )
                ).model_dump(mode="json")
            except JiraError as error:
                raise AgentError(error.code, error.message, retryable=error.retryable) from error
            merged = [*data["items"], *page["items"]]
            if len(json.dumps(merged, ensure_ascii=False)) > agent.config.context_max_chars - 1000:
                break
            data = {**page, "items": merged}

    # All tool output is bounded before being sent to the model. Never silently truncate a page.
    encoded = json.dumps(data, ensure_ascii=False)
    if len(encoded) > agent.config.context_max_chars:
        raise AgentError(
            "TOOL_RESULT_TOO_LARGE",
            "Результат Jira слишком большой. Уменьшите число задач или уточните вопрос.",
        )
    # Avoid duplicating full task content in both a page record and individual records.
    task_page = action in {"my_tasks", "board_tasks"}
    summary = {k: v for k, v in data.items() if k != "items"} if task_page else data
    if task_page:
        summary["returned_count"] = len(data["items"])
    if action == "task":
        summary = {"issue_key": data["key"]}
    records = [{"id": "J1", "kind": "jira", "data": summary}]
    # Only actual task URLs from the trusted transport become public citations.
    items = data.get("items", []) if isinstance(data, dict) else []
    if action == "task":
        items = [data]
    for item in items:
        if not item.get("url") or not item.get("key"):
            continue
        content = json.dumps(item, ensure_ascii=False)
        source = AgentSource(
            title=f"{item['key']}: {item['summary']}",
            document_path=f"jira/{item['key']}",
            section="Jira",
            url=item["url"],
            version=hashlib.sha256(content.encode()).hexdigest(),
            quote=content,
        )
        records.append(
            {
                "id": f"J{len(records) + 1}",
                "kind": "jira_task",
                "data": item,
                "source": source.model_dump(),
            }
        )
    return records


def validate_tool_answer(raw, records):
    try:
        result = GenerationResult.model_validate(raw)
        content = result.content.strip()
        if not content or "\x00" in content or re.search(r"https?://", content, re.IGNORECASE):
            raise ValueError("Invalid tool answer text")
        content.encode("utf-8")
        known = {record["id"]: record for record in records}
        content = without_record_labels(content, known)
        if not content:
            raise ValueError("Answer contains only record labels")
        ids = list(dict.fromkeys(result.source_ids))
        if any(ref not in known for ref in ids):
            raise ValueError("Unknown tool record")
        if result.status == "answered" and not ids:
            raise ValueError("Tool answer requires evidence")
        # J1 is the page-level record; include real task links when that page is cited.
        cited = list(known.values()) if "J1" in ids else [known[ref] for ref in ids]
        sources = [AgentSource(**r["source"]) for r in cited if "source" in r]
        return AgentAnswer(content=content, status=result.status, sources=sources, basis="tools")
    except (ValueError, TypeError, ValidationError) as error:
        raise AgentError(
            "INVALID_AGENT_RESPONSE", "Ответ не подтверждён результатами инструментов."
        ) from error

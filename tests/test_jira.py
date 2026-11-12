"""Jira protocol and tool behavior, without network calls or real credentials."""

import base64
import io
import json
from copy import deepcopy
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from agent.clients.jira import JiraClient, JiraConfig, JiraError, _NoRedirect
from agent.tools.jira import JiraTools


class Opener:
    def __init__(self, *results):
        self.results = list(results)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return io.BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())


def tools_for(*results, **settings):
    config = JiraConfig(
        base_url="https://example.atlassian.net",
        email="intern@example.org",
        api_token="test-token-not-a-secret",
        **settings,
    )
    opener = Opener(*results)
    return JiraTools(JiraClient(config, opener=opener)), opener


@pytest.fixture
def issue():
    return {
        "id": "10001",
        "key": "SCRUM-1",
        "fields": {
            "summary": "Подготовить окружение",
            "status": {"name": "В работе", "statusCategory": {"key": "indeterminate"}},
            "issuetype": {"name": "Подзадача"},
            "priority": {"name": "High"},
            "assignee": {"accountId": "intern-id", "displayName": "Владимир"},
            "project": {"key": "SCRUM"},
            "duedate": "2026-11-17",
            "created": "2026-11-12T12:00:00.000+0000",
            "updated": "2026-11-12T13:00:00.000+0000",
        },
    }


def paragraph(text):
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def test_my_tasks_uses_configured_board_and_current_user(issue):
    tools, opener = tools_for({"issues": [issue], "isLast": True}, board_id=1)
    page = tools.get_my_tasks()
    request, timeout = opener.requests[0]
    url = urlsplit(request.full_url)
    query = parse_qs(url.query)
    assert request.method == "GET"
    assert url.path == "/rest/software/1.0/board/1/issue"
    assert query["jql"] == [
        'assignee = currentUser() AND statusCategory != "Done" ORDER BY Rank ASC'
    ]
    assert "description" not in query["fields"][0]
    assert timeout == 20
    assert (
        request.get_header("Authorization")
        == "Basic " + base64.b64encode(b"intern@example.org:test-token-not-a-secret").decode()
    )
    assert page.items[0].key == "SCRUM-1"
    assert page.items[0].assignee.account_id == "intern-id"
    assert page.items[0].issue_type == "Подзадача"
    assert page.items[0].due_date == "2026-11-17"
    assert page.items[0].url == "https://example.atlassian.net/browse/SCRUM-1"
    assert not page.has_more
    assert page.model_dump(mode="json")["items"][0]["summary"] == "Подготовить окружение"


def test_site_search_scoped_token_and_explicit_account(issue):
    tools, opener = tools_for(
        {"issues": [issue], "isLast": True},
        cloud_id="cloud-123",
        account_id='id"\\suffix',
    )
    tools.get_my_tasks(include_done=True)
    request, _ = opener.requests[0]
    assert request.method == "POST"
    assert request.full_url == "https://api.atlassian.com/ex/jira/cloud-123/rest/api/3/search/jql"
    data = json.loads(request.data)
    assert data["jql"] == 'assignee = "id\\"\\\\suffix" ORDER BY priority DESC, updated DESC'
    assert "nextPageToken" not in data


def test_task_cursor_continues_with_same_board_and_filters(issue):
    tools, opener = tools_for(
        {"issues": [issue], "isLast": False, "nextPageToken": "opaque+/="},
        {"issues": [], "isLast": True},
        board_id=1,
    )
    first = tools.get_my_tasks(limit=1)
    second = tools.get_my_tasks(limit=1, next_page_token=first.next_page_token)
    assert first.has_more
    assert not second.has_more
    params = [parse_qs(urlsplit(request.full_url).query) for request, _ in opener.requests]
    assert params[0]["jql"] == params[1]["jql"]
    assert params[1]["nextPageToken"] == ["opaque+/="]


def test_search_jql_and_board_override():
    tools, opener = tools_for({"issues": [], "isLast": True}, board_id=1)
    tools.search_tasks('project = "SCRUM" AND summary ~ "docker"', board_id=7)
    assert urlsplit(opener.requests[0][0].full_url).path == "/rest/software/1.0/board/7/issue"


def test_get_board_tasks_does_not_filter_other_assignees_or_done():
    tools, opener = tools_for({"issues": [], "isLast": True})
    tools.get_board_tasks(1)
    query = parse_qs(urlsplit(opener.requests[0][0].full_url).query)
    assert query["jql"] == ["ORDER BY Rank ASC"]


def test_board_and_comment_offset_pagination():
    board = {"id": 1, "name": "Стажировка", "type": "scrum", "location": {"projectKey": "SCRUM"}}
    comment = {
        "id": "10",
        "author": {"accountId": "mentor", "displayName": "Наставник"},
        "body": {"type": "doc", "content": [paragraph("Начни с README")]},
        "created": "2026-11-12T12:00:00.000+0000",
        "updated": "2026-11-12T12:00:00.000+0000",
    }
    tools, opener = tools_for(
        {"startAt": 0, "maxResults": 1, "isLast": False, "values": [board]},
        {"startAt": 1, "maxResults": 1, "isLast": True, "values": []},
        {"startAt": 0, "maxResults": 1, "total": 2, "comments": [comment]},
        {"startAt": 1, "maxResults": 1, "total": 2, "comments": [comment]},
    )
    first = tools.list_boards(name="Стажировка", limit=1)
    assert first.items[0].project_key == "SCRUM"
    assert first.has_more and first.next_start_at == 1
    assert not tools.list_boards(start_at=first.next_start_at).has_more
    comments = tools.get_comments("SCRUM-1", limit=1)
    assert comments.items[0].text == "Начни с README"
    assert comments.total == 2 and comments.next_start_at == 1
    assert not tools.get_comments("SCRUM-1", start_at=1, limit=1).has_more
    assert all(request.method == "GET" for request, _ in opener.requests)


def test_task_details_extract_adf_and_references(issue):
    issue["fields"].update(
        {
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    paragraph("Установить зависимости"),
                    {
                        "type": "bulletList",
                        "content": [
                            {"type": "listItem", "content": [paragraph("Python")]},
                            {"type": "listItem", "content": [paragraph("Docker")]},
                        ],
                    },
                    {
                        "type": "paragraph",
                        "content": [
                            {"type": "mention", "attrs": {"text": "@Наставник", "id": "mentor"}},
                            {"type": "hardBreak"},
                            {"type": "inlineCard", "attrs": {"url": "https://example.org"}},
                        ],
                    },
                ],
            },
            "labels": ["onboarding"],
            "parent": {"key": "SCRUM-2", "fields": {"summary": "Настройка проекта"}},
            "subtasks": [{"key": "SCRUM-4", "fields": {"summary": "Проверить запуск"}}],
        }
    )
    tools, opener = tools_for(issue)
    task = tools.get_task("SCRUM-1")
    assert (
        task.description
        == "Установить зависимости\nPython\nDocker\n@Наставник\nhttps://example.org"
    )
    assert task.parent.key == "SCRUM-2"
    assert task.subtasks[0].key == "SCRUM-4"
    assert task.labels == ["onboarding"]
    assert "description" in parse_qs(urlsplit(opener.requests[0][0].full_url).query)["fields"][0]


def test_nullable_fields_and_plain_text_description(issue):
    issue["fields"].update(
        {"assignee": None, "priority": None, "duedate": None, "description": "Plain text"}
    )
    tools, _ = tools_for(issue)
    task = tools.get_task("10001")
    assert task.assignee is None and task.priority is None and task.due_date is None
    assert task.description == "Plain text"


def test_profile_and_board():
    tools, _ = tools_for(
        {"accountId": "intern-id", "displayName": "Владимир", "emailAddress": "ignored"},
        {"id": 1, "name": "Demo", "type": "kanban"},
    )
    assert tools.get_myself().account_id == "intern-id"
    assert tools.get_board(1).type == "kanban"


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        (400, "JIRA_INVALID_REQUEST", False),
        (401, "JIRA_UNAUTHORIZED", False),
        (403, "JIRA_FORBIDDEN", False),
        (404, "JIRA_NOT_FOUND", False),
        (429, "JIRA_RATE_LIMITED", True),
        (503, "JIRA_UNAVAILABLE", True),
        (302, "JIRA_UNAVAILABLE", False),
    ],
)
def test_http_errors_are_sanitized(status, code, retryable):
    error = HTTPError(
        "https://example.atlassian.net",
        status,
        "provider secret",
        {"Retry-After": "7"},
        io.BytesIO(b"test-token-not-a-secret SQL private data"),
    )
    tools, _ = tools_for(error)
    with pytest.raises(JiraError) as caught:
        tools.get_myself()
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert caught.value.status_code == status
    assert caught.value.retry_after_seconds == 7
    assert "secret" not in str(caught.value)
    assert error.fp.closed


@pytest.mark.parametrize(
    "failure,code",
    [
        (TimeoutError("private host"), "JIRA_TIMEOUT"),
        (URLError("private host"), "JIRA_UNAVAILABLE"),
        (b"<html>login</html>", "JIRA_INVALID_RESPONSE"),
        (b"[]", "JIRA_INVALID_RESPONSE"),
        ({"errorMessages": ["private error"]}, "JIRA_INVALID_RESPONSE"),
        ({}, "JIRA_INVALID_RESPONSE"),
    ],
)
def test_transport_and_schema_failures(failure, code):
    tools, _ = tools_for(failure)
    with pytest.raises(JiraError) as caught:
        tools.get_myself()
    assert caught.value.code == code


@pytest.mark.parametrize(
    "page",
    [
        {"issues": []},
        {"issues": [], "isLast": False},
        {"issues": [], "isLast": "false"},
        {"issues": {}, "isLast": True},
        {"issues": [], "isLast": False, "nextPageToken": 123},
        {"issues": [], "isLast": True, "nextPageToken": "contradiction"},
        {"issues": [], "isLast": False, "nextPageToken": "repeat"},
    ],
)
def test_malformed_task_pages_are_not_mistaken_for_empty_results(page):
    tools, _ = tools_for(page)
    with pytest.raises(JiraError, match="некорректные"):
        tools.get_my_tasks(next_page_token="repeat")


@pytest.mark.parametrize(
    "page",
    [
        {"values": [], "startAt": 0},
        {"values": [], "startAt": 0, "isLast": False},
        {"values": [], "startAt": 1, "isLast": True},
        {"values": [], "startAt": 0, "total": "2"},
    ],
)
def test_malformed_offset_pages(page):
    tools, _ = tools_for(page)
    with pytest.raises(JiraError) as caught:
        tools.list_boards()
    assert caught.value.code == "JIRA_INVALID_RESPONSE"


@pytest.mark.parametrize(
    "method,args,kwargs",
    [
        ("get_task", ("../myself",), {}),
        ("get_task", ("SCRUM-1?fields=*all",), {}),
        ("get_comments", ("https://other.example",), {}),
        ("get_board", (True,), {}),
        ("get_board_tasks", (None,), {}),
        ("get_my_tasks", (), {"limit": 0}),
        ("get_my_tasks", (), {"limit": 101}),
        ("get_my_tasks", (), {"include_done": "false"}),
        ("list_boards", (), {"start_at": -1}),
        ("search_tasks", ("",), {}),
        ("search_tasks", ("project = SCRUM",), {"next_page_token": ""}),
    ],
)
def test_invalid_inputs_do_not_send_http(method, args, kwargs):
    tools, opener = tools_for()
    with pytest.raises(JiraError) as caught:
        getattr(tools, method)(*args, **kwargs)
    assert caught.value.code == "JIRA_INVALID_REQUEST"
    assert not opener.requests


@pytest.mark.parametrize(
    "settings",
    [
        {"base_url": "http://example.atlassian.net"},
        {"base_url": "https://user:password@example.atlassian.net"},
        {"base_url": "https://example.atlassian.net/other"},
        {"api_token": ""},
        {"email": ""},
        {"email": "name:other@example.org"},
        {"board_id": -1},
        {"board_id": True},
        {"cloud_id": "../another"},
        {"request_timeout": float("nan")},
        {"request_timeout": 0},
        {"account_id": "id\nOR 1=1"},
    ],
)
def test_config_validation(settings):
    defaults = {
        "base_url": "https://example.atlassian.net",
        "email": "a@b.org",
        "api_token": "secret",
    }
    with pytest.raises(JiraError) as caught:
        JiraConfig(**(defaults | settings))
    assert caught.value.code == "JIRA_CONFIGURATION_ERROR"


def test_credentials_not_in_repr_and_environment_config(monkeypatch):
    for key, value in {
        "JIRA_BASE_URL": "https://example.atlassian.net/",
        "JIRA_EMAIL": "a@b.org",
        "JIRA_API_TOKEN": "secret-value",
        "JIRA_BOARD_ID": "1",
        "JIRA_CLOUD_ID": "",
        "JIRA_ACCOUNT_ID": "",
        "JIRA_REQUEST_TIMEOUT": "5",
    }.items():
        monkeypatch.setenv(key, value)
    config = JiraConfig.from_env()
    assert config.board_id == 1 and config.request_timeout == 5
    assert "secret-value" not in repr(config) and "a@b.org" not in repr(config)
    monkeypatch.setenv("JIRA_BOARD_ID", "invalid")
    with pytest.raises(JiraError) as caught:
        JiraConfig.from_env()
    assert caught.value.code == "JIRA_CONFIGURATION_ERROR"


def test_redirects_never_forward_authorization():
    assert (
        _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://other.example")
        is None
    )


def test_missing_task_status_is_an_error(issue):
    broken = deepcopy(issue)
    del broken["fields"]["status"]
    tools, _ = tools_for(broken)
    with pytest.raises(JiraError) as caught:
        tools.get_task("SCRUM-1")
    assert caught.value.code == "JIRA_INVALID_RESPONSE"

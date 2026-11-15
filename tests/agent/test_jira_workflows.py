import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest

from agent.clients.jira import JiraClient, JiraConfig, JiraError
from agent.tools.jira import JiraTools


@pytest.fixture
def transport():
    class Opener:
        responses = {}
        calls = []

        def open(self, request, *, timeout):
            url = urlsplit(request.full_url)
            self.calls.append(
                (url.path, parse_qs(url.query), json.loads(request.data) if request.data else None)
            )
            return BytesIO(json.dumps(self.responses[url.path]).encode())

    opener = Opener()
    config = JiraConfig("https://jira.example.test", "fixture@example.test", "fixture-token")
    return JiraTools(JiraClient(config, opener=opener)), opener


def test_board_search_returns_offset_and_preserves_name_filter(transport):
    tools, opener = transport
    path = "/rest/agile/1.0/board"
    board = {"id": 7, "name": "Тестовая доска", "type": "scrum", "location": {"projectKey": "DEMO"}}
    opener.responses[path] = {"values": [board], "startAt": 1, "total": 4}
    page = tools.list_boards(name="Тестовая доска", start_at=1, limit=1)
    assert page.has_more and page.next_start_at == 2
    assert page.items[0].project_key == "DEMO"
    assert opener.calls[-1][1] == {
        "name": ["Тестовая доска"],
        "startAt": ["1"],
        "maxResults": ["1"],
    }
    opener.responses[f"{path}/7"] = board
    assert tools.get_board(7) == page.items[0]
    opener.responses["/rest/api/3/myself"] = {"accountId": "test-intern", "displayName": "Стажёр"}
    assert tools.get_myself().account_id == "test-intern"


def test_task_and_comments_convert_provider_rich_text_to_plain_text(transport):
    tools, opener = transport
    path = "/rest/api/3/issue/DEMO-7"
    body = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "mention", "attrs": {"text": "@fixture"}},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "Документация "},
                    {"type": "inlineCard", "attrs": {"url": "https://kb.example.test"}},
                    {"type": "emoji", "attrs": {"text": " ✓"}},
                ],
            }
        ],
    }
    opener.responses[path] = {
        "id": "7",
        "key": "DEMO-7",
        "fields": {
            "summary": "Тестовая задача",
            "status": {"name": "В работе"},
            "description": body,
            "assignee": {"accountId": "test-intern", "displayName": "Стажёр"},
            "parent": {"key": "DEMO-1", "fields": {"summary": "Родительская задача"}},
            "subtasks": [{"key": "DEMO-8", "fields": {"summary": "Подзадача"}}],
        },
    }
    task = tools.get_task("DEMO-7")
    assert task.description == "@fixture\nДокументация https://kb.example.test ✓"
    assert (task.parent.key, task.subtasks[0].key) == ("DEMO-1", "DEMO-8")
    assert task.assignee.account_id == "test-intern"
    opener.responses[f"{path}/comment"] = {
        "startAt": 0,
        "total": 2,
        "comments": [{"id": "7", "body": body, "created": "2030-05-01", "updated": "2030-05-01"}],
    }
    page = tools.get_comments("DEMO-7", limit=1)
    assert page.has_more and page.next_start_at == 1
    assert page.items[0].text == task.description
    assert opener.calls[-1][1]["orderBy"] == ["created"]


def test_board_queries_keep_board_and_cursor_and_site_search_stays_separate(transport):
    tools, opener = transport
    board_path = "/rest/software/1.0/board/7/issue"
    site_path = "/rest/api/3/search/jql"
    opener.responses[board_path] = opener.responses[site_path] = {"issues": [], "isLast": True}
    assert tools.get_board_tasks(7, next_page_token="test+/=").items == []
    path, params, body = opener.calls[-1]
    assert path == board_path
    assert params["nextPageToken"] == ["test+/="]
    assert body is None
    assert tools.search_tasks("project = DEMO", next_page_token="page-2").items == []
    path, _, body = opener.calls[-1]
    assert path == site_path
    assert body["jql"] == "project = DEMO" and body["nextPageToken"] == "page-2"


@pytest.mark.parametrize(
    "data",
    [
        {"values": [], "startAt": 1, "total": 0},
        {"values": [], "startAt": 0, "isLast": False},
        {"values": "bad", "startAt": 0, "total": 0},
    ],
)
def test_broken_offset_page_is_never_rendered_as_empty_success(transport, data):
    tools, opener = transport
    opener.responses["/rest/agile/1.0/board"] = data
    with pytest.raises(JiraError) as failure:
        tools.list_boards()
    assert failure.value.code == "JIRA_INVALID_RESPONSE"


@pytest.mark.parametrize(
    "action",
    [
        lambda tools: tools.get_board(0),
        lambda tools: tools.get_task("../test"),
        lambda tools: tools.list_boards(limit=101),
        lambda tools: tools.search_tasks(" "),
        lambda tools: tools.get_my_tasks(include_done="yes"),
    ],
)
def test_invalid_jira_arguments_fail_before_network(transport, action):
    tools, opener = transport
    with pytest.raises(JiraError) as failure:
        action(tools)
    assert failure.value.code == "JIRA_INVALID_REQUEST"
    assert opener.calls == []

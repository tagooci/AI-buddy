from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import agent.graph as rag
import agent.tool_results as tools
from agent.config import AgentConfig
from agent.schemas import AgentError, Deadline, GenerationResult, JiraRequest, PreparedQuery
from agent.service import Agent
from app.services.answers import validate_answer
from contracts.jira import JiraPage, JiraTask


@pytest.fixture
def tool_agent(semantic_model):
    config = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    agent = Agent(
        config,
        user_id=uuid4(),
        llm=SimpleNamespace(
            structured=Mock(
                return_value=GenerationResult(
                    content="Данные инструмента.", status="answered", source_ids=["T1"]
                )
            )
        ),
        embeddings=SimpleNamespace(embed=Mock(side_effect=AssertionError("No embeddings"))),
        connect=Mock(side_effect=AssertionError("No document search")),
    )
    semantic_model(agent, lambda: "read_jira" if agent.jira_factory else "get_my_team")
    return agent


def test_team_receives_server_user_and_is_grounded(tool_agent, monkeypatch):
    agent = tool_agent
    factory = Mock()
    agent.team_session_factory = factory
    read = Mock(return_value=[{"name": "Platform", "members": []}])
    monkeypatch.setattr(tools, "get_my_team", read)
    result = validate_answer(agent.answer("какая у меня команда", []))
    assert result.basis == "tools"
    assert result.status == "answered"
    assert result.sources == []
    assert read.call_args.args[0] == agent.user_id
    assert read.call_args.kwargs["session_factory"] is factory
    agent.connect.assert_not_called()
    agent.embeddings.embed.assert_not_called()


def test_team_requires_user(tool_agent):
    tool_agent.user_id = None
    with pytest.raises(AgentError, match="пользователь"):
        tool_agent.answer("какая у меня команда", [])


def task():
    return JiraTask(
        key="TEST-1",
        summary="Task",
        url="https://jira.example/browse/TEST-1",
        status="Open",
        id="1",
    )


def test_my_tasks_calls_real_dispatch_and_preserves_links(tool_agent):
    agent = tool_agent
    jira = SimpleNamespace(
        get_my_tasks=Mock(return_value=JiraPage[JiraTask](items=[task()], has_more=True))
    )
    agent.jira_factory = Mock(return_value=jira)
    agent.llm.structured.return_value = GenerationResult(
        content="Показана часть задач: TEST-1.", status="answered", source_ids=["J2"]
    )
    result = validate_answer(agent.answer("какие задачи у меня в jira", []))
    jira.get_my_tasks.assert_called_once_with(include_done=False, board_id=None, limit=20)
    assert result.sources[0].url == task().url
    assert result.basis == "tools"
    records = agent.llm.structured.call_args.args[1]["RECORDS"]
    assert records[0]["data"]["has_more"] is True
    assert "source" not in records[1]
    assert "items" not in records[0]["data"]


def test_empty_jira_page_is_successful_evidence(tool_agent):
    agent = tool_agent
    agent.jira_factory = lambda _: SimpleNamespace(
        get_my_tasks=lambda **kw: JiraPage[JiraTask](items=[], has_more=False)
    )
    agent.llm.structured.return_value = GenerationResult(
        content="Задач по этим фильтрам нет.", status="answered", source_ids=["J1"]
    )
    assert agent.answer("мои задачи в jira", []).status == "answered"


def test_jira_error_is_not_empty_result(tool_agent):
    from agent.clients.jira import JiraError

    def unavailable(_):
        raise JiraError("JIRA_UNAVAILABLE", "Недоступна", retryable=True)

    tool_agent.jira_factory = unavailable
    with pytest.raises(AgentError) as error:
        tool_agent.answer("мои задачи в jira", [])
    assert error.value.code == "JIRA_UNAVAILABLE"
    assert error.value.retryable
    assert all(
        call.args[2] is not GenerationResult for call in tool_agent.llm.structured.call_args_list
    )


def test_missing_task_key_clarifies_without_tool_call(tool_agent, monkeypatch):
    monkeypatch.setattr(
        rag,
        "prepare",
        lambda *a, **kw: PreparedQuery(
            query="Комментарии задачи", intent="jira", jira=JiraRequest(action="comments")
        ),
    )
    tool_agent.jira_factory = Mock(side_effect=AssertionError("No Jira call"))
    result = tool_agent.answer("покажи комментарии задачи", [])
    assert result.status == "needs_clarification"
    tool_agent.jira_factory.assert_not_called()


def test_pause_after_tool_read_does_not_repeat_read(tool_agent, monkeypatch):
    read = Mock(return_value=[])
    monkeypatch.setattr(tools, "get_my_team", read)
    saver = InMemorySaver()
    graph = rag.build_graph(tool_agent, saver, Deadline.after(30))

    assert (
        rag.drive_graph(
            graph,
            "team",
            "какая у меня команда",
            [],
            lambda: (
                graph.get_state({"configurable": {"thread_id": "team"}}).next
                == ("review_evidence",)
            ),
        )
        is None
    )
    assert graph.get_state({"configurable": {"thread_id": "team"}}).next == ("review_evidence",)
    graph = rag.build_graph(tool_agent, saver, Deadline.after(30))
    assert rag.drive_graph(graph, "team", "ignored", []).basis == "tools"
    assert read.call_count == 1


def test_fabricated_tool_reference_rejected(tool_agent, monkeypatch):
    monkeypatch.setattr(tools, "get_my_team", lambda *a, **kw: [])
    tool_agent.llm.structured.return_value = GenerationResult(
        content="Invented", status="answered", source_ids=["S1"]
    )
    with pytest.raises(AgentError, match="инструментов"):
        tool_agent.answer("какая у меня команда", [])


def test_shared_credentials_not_available_to_other_users():
    with pytest.raises(AgentError) as error:
        tools.jira_for_demo_user(uuid4(), uuid4(), Deadline.after(5))
    assert error.value.code == "JIRA_FORBIDDEN"


@pytest.mark.parametrize(
    "action,method,arguments",
    [
        ("task", "get_task", {"issue_key": "TEST-1"}),
        ("comments", "get_comments", {"issue_key": "TEST-1", "start_at": 20}),
        ("boards", "list_boards", {"start_at": 20}),
        ("board", "get_board", {"board_id": 5}),
        ("board_tasks", "get_board_tasks", {"board_id": 5}),
        ("myself", "get_myself", {}),
    ],
)
def test_jira_dispatch_allowlist(tool_agent, action, method, arguments):
    result = SimpleNamespace(model_dump=lambda **kw: {"items": [], "has_more": False})
    call = Mock(return_value=result)
    tool_agent.jira_factory = lambda _: SimpleNamespace(**{method: call})
    if action == "task":
        call.return_value = task()
    records = tools.read_jira(
        tool_agent, JiraRequest(action=action, **arguments), Deadline.after(5)
    )
    assert records[0]["id"] == "J1"
    assert call.call_count == 1


def test_jira_budget_is_recomputed_for_every_http_request():
    from io import BytesIO

    from agent.clients.jira import JiraClient, JiraConfig

    opener = SimpleNamespace(
        open=Mock(side_effect=[BytesIO(b'{"accountId":"1"}'), BytesIO(b'{"accountId":"1"}')])
    )
    budgets = iter([3.0, 1.0])
    client = JiraClient(
        JiraConfig(
            base_url="https://example.atlassian.net",
            email="test@example.com",
            api_token="test-only",
        ),
        opener=opener,
        timeout_provider=lambda: next(budgets),
    )
    client.myself()
    client.myself()
    assert [call.kwargs["timeout"] for call in opener.open.call_args_list] == [3.0, 1.0]


def test_missing_jira_credentials_are_an_explicit_configuration_error(tool_agent, monkeypatch):
    for key in ["JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"]:
        monkeypatch.delenv(key, raising=False)
    user = tool_agent.user_id
    tool_agent.jira_factory = lambda deadline: tools.jira_for_demo_user(user, user, deadline)
    with pytest.raises(AgentError) as error:
        tool_agent.answer("мои задачи в jira", [])
    assert error.value.code == "JIRA_CONFIGURATION_ERROR"
    assert all(
        call.args[2] is not GenerationResult for call in tool_agent.llm.structured.call_args_list
    )


def test_github_latest_reports_closed_pr_and_links(tool_agent, semantic_model, monkeypatch):
    from agent.tools import github

    agent = tool_agent
    semantic_model(agent, "read_github")
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "Intern")
    base = "/repos/example/notes"
    responses = {
        f"{base}/pulls": [
            {"number": 4, "user": {"login": "other"}},
            {"number": 3, "user": {"login": "intern"}},
        ],
        f"{base}/pulls/3": {
            "title": "Search notes", "state": "closed", "merged": False,
            "closed_at": "2026-11-14T17:00:00Z",
        },
        f"{base}/issues/3/events": [
            {"event": "closed", "created_at": "2026-11-13T17:00:00Z", "actor": {"login": "old"}},
            {"event": "reopened", "created_at": "2026-11-13T18:00:00Z"},
            {"event": "closed", "created_at": "2026-11-14T17:00:00Z", "actor": {"login": "mentor"}},
        ],
        f"{base}/pulls/3/reviews": [],
        f"{base}/pulls/3/comments": [],
        f"{base}/issues/3/comments": [
            {"id": 42, "user": {"login": "reviewer"}, "body": "Закрываю как дубликат."},
        ],
    }
    read = Mock(side_effect=lambda path, deadline, **params: responses[path])
    monkeypatch.setattr(github, "_read", read)

    result = validate_answer(agent.answer("Посмотри мой последний PR", []))

    assert read.call_args_list[0].kwargs["state"] == "all"
    assert read.call_args_list[0].kwargs["sort"] == "created"
    assert "закрыт без слияния" in result.content
    assert "Закрыт 14.11.2026 в 20:00:00 МСК · mentor." in result.content
    assert "Закрываю как дубликат" in result.content
    assert result.sources[-1].url == "https://github.com/example/notes/pull/3#issuecomment-42"


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["APPROVED"], "получено одобрение, PR открыт"),
        (["APPROVED", "CHANGES_REQUESTED"], "запрошены правки"),
        (["CHANGES_REQUESTED", "APPROVED", "COMMENTED"], "получено одобрение, PR открыт"),
        (["APPROVED", "DISMISSED"], "открыт, решения по ревью нет"),
    ],
)
def test_github_review_decisions(states, expected):
    from agent.tools.github import _review_decisions, _status

    pr = {"state": "open", "draft": False, "merged": False}
    reviews = [{"state": state, "user": {"login": "reviewer"}} for state in states]

    assert _status(pr, _review_decisions(reviews)) == expected


@pytest.mark.parametrize(
    ("question", "number"),
    [
        ("Посмотри мой последний PR по сервису заметок", None),
        ("Что написал ревьюер в GitHub PR #2 по сервису заметок?", 2),
    ],
)
def test_github_explicit_request_overrides_number_from_history(tool_agent, question, number):
    from agent.schemas import AgentAnswer, GitHubRequest, ToolSelection, UnderstoodRequest

    agent = tool_agent

    def respond(prompt, payload, schema, deadline):
        if schema is UnderstoodRequest:
            return UnderstoodRequest(question="Покажи PR #1", required_facts=["Статус"])
        assert schema is ToolSelection
        return ToolSelection(tool="read_github", github=GitHubRequest(number=1))

    agent.llm.structured.side_effect = respond
    agent.github_reader = Mock(
        return_value=AgentAnswer(content="Последний PR", status="answered", sources=[], basis="tools")
    )

    agent.answer(question, [])

    assert agent.github_reader.call_args.args[0].number == number



def test_github_lists_all_demo_user_prs(tool_agent, semantic_model, monkeypatch):
    from agent.tools import github

    agent = tool_agent
    semantic_model(agent, "read_github")
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    pulls = [
        {"number": number, "title": f"Notes {number}", "draft": False,
         "state": "closed" if number == 3 else "open", "user": {"login": author}}
        for number, author in [(4, "other"), (3, "intern"), (2, "intern"), (1, "intern")]
    ]
    responses = {"/repos/example/notes/pulls": pulls, "/repos/example/notes/pulls/3": {"merged": False}}
    read = Mock(side_effect=lambda path, deadline, **params: responses[path])
    monkeypatch.setattr(github, "_read", read)

    result = validate_answer(agent.answer("какие у меня есть PR?", []))

    assert [source.url.rsplit("/", 1)[1] for source in result.sources] == ["3", "2", "1"]
    assert "закрыт без слияния" in result.content
    assert read.call_count == 2


def test_github_two_numbers_preserve_success(tool_agent, semantic_model):
    from agent.schemas import AgentAnswer

    def read(request, deadline):
        if request.number == 99999:
            raise AgentError("GITHUB_NOT_FOUND", "GitHub не нашёл PR.")
        return AgentAnswer(content=f"Открыт PR #{request.number}", status="answered", sources=[])

    semantic_model(tool_agent, "read_github")
    tool_agent.github_reader = Mock(side_effect=read)

    result = tool_agent.answer("Что там с PR 1 и 99999?", [])

    assert result.status == "answered"
    assert [item.state for item in result.task_results] == ["complete", "unavailable"]
    assert result.task_results[1].error_code == "GITHUB_NOT_FOUND"
    assert [call.args[0].number for call in tool_agent.github_reader.call_args_list] == [1, 99999]


@pytest.mark.parametrize(("previous", "number"), [([3, 2, 1], 3), ([7, 6, 5], None)])
def test_github_followup_after_list_uses_pr_number(tool_agent, previous, number):
    from agent.schemas import AgentAnswer

    tool_agent.dialogue_context = {"github_pr_list": previous}
    tool_agent.github_reader = Mock(
        return_value=AgentAnswer(content="Закрыт", status="answered", sources=[])
    )

    answer = tool_agent.answer("А кто закрыл третий?", [])

    if number is None:
        assert answer.status == "needs_clarification"
        tool_agent.github_reader.assert_not_called()
    else:
        assert tool_agent.github_reader.call_args.args[0].number == number
    tool_agent.llm.structured.assert_not_called()


@pytest.mark.parametrize(
    ("tests", "ruff", "expected"),
    [
        ("success", "success", ("Tests — прошла", "Ruff — прошла")),
        ("failure", "success", ("Tests — упала", "Ruff — прошла")),
        ("success", "failure", ("Tests — прошла", "Ruff — упала")),
        ("failure", "failure", ("Tests — упала", "Ruff — упала")),
        (None, "success", ("Tests — выполняется", "Ruff — прошла")),
    ],
)
def test_github_ci_reports_each_check_for_the_pr_head(
    tool_agent, monkeypatch, tests, ruff, expected
):
    from agent.tools import github

    agent = tool_agent
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    sha = "a" * 40
    base = "/repos/example/notes"
    url = "https://github.com/example/notes/actions/runs/10/job/123"
    read = Mock(side_effect=[
        {"head": {"sha": sha}},
        {
            "total_count": 2,
            "check_runs": [
                {"id": 1, "name": "Tests", "status": "completed" if tests else "in_progress",
                 "conclusion": tests, "html_url": url},
                {"id": 2, "name": "Ruff", "status": "completed", "conclusion": ruff},
            ],
        },
    ])
    monkeypatch.setattr(github, "_read", read)

    answer = validate_answer(agent.answer("Что с CI в PR #4?", []))

    assert all(label in answer.content for label in expected)
    assert any(source.url == url for source in answer.sources)
    assert "коммит aaaaaaa" in answer.content
    assert [call.args[0] for call in read.call_args_list] == [
        f"{base}/pulls/4", f"{base}/commits/{sha}/check-runs"
    ]
    assert read.call_args.kwargs["filter"] == "latest"


def test_github_attention_filters_open_pulls_and_keeps_reasons(tool_agent, monkeypatch):
    from agent.tools import github

    agent = tool_agent
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    base = "/repos/example/notes"
    pulls = [
        {
            "number": n, "title": f"PR {n}", "state": "open",
            "head": {"sha": str(n) * 40}, "user": {"login": author},
        }
        for n, author in [(3, "other"), (2, "intern"), (1, "intern")]
    ]
    responses = {
        f"{base}/pulls": pulls,
        f"{base}/pulls/2/reviews": [{"state": "CHANGES_REQUESTED", "user": {"login": "mentor"}}],
        f"{base}/pulls/1/reviews": [],
        **{
            f"{base}/commits/{str(n) * 40}/check-runs": {
                "check_runs": [{"name": "Tests", "status": "completed", "conclusion": result}],
            }
            for n, result in [(2, "failure"), (1, "success")]
        },
    }
    read = Mock(side_effect=lambda path, deadline, **params: responses[path])
    monkeypatch.setattr(github, "_read", read)

    answer = agent.answer("Какие мои PR требуют внимания?", [])

    assert "запрошены правки" in answer.content and "ошибки CI: Tests" in answer.content
    assert [source.url.rsplit("/", 1)[1] for source in answer.sources] == ["2"]
    assert read.call_args_list[0].kwargs["state"] == "open"


@pytest.mark.parametrize("failed", [True, False])
def test_github_failed_checks_show_names_without_error_text(tool_agent, monkeypatch, failed):
    from agent.tools import github

    agent = tool_agent
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    sha = "c" * 40
    read = Mock(side_effect=[
        {"head": {"sha": sha}},
        {"check_runs": [
            {"id": 1, "name": "Tests", "status": "completed",
             "conclusion": "failure" if failed else "success",
             "output": {"summary": "AssertionError: 422 != 400"}},
            {"id": 2, "name": "Ruff", "status": "completed", "conclusion": "success"},
        ]},
    ])
    monkeypatch.setattr(github, "_read", read)
    download = Mock(side_effect=AssertionError("Unexpected network request"))
    monkeypatch.setattr(github, "urlopen", download)

    answer = agent.answer("Что конкретно упало в PR #7?", [])

    expected = "Tests — упала" if failed else "нет упавших проверок"
    assert expected in answer.content
    assert "AssertionError" not in answer.content
    assert "Ruff" not in answer.content
    assert [call.args[0] for call in read.call_args_list] == [
        "/repos/example/notes/pulls/7", f"/repos/example/notes/commits/{sha}/check-runs"
    ]
    download.assert_not_called()


def test_github_displays_current_reviewer_decisions_with_links(tool_agent, monkeypatch):
    from agent.tools import github

    agent = tool_agent
    agent.github_reader = lambda request, budget: github.read_github_for_demo_user(
        agent.user_id, agent.user_id, request, budget
    )
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "example/notes")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    path = "/repos/example/notes/pulls/1"
    reviews = [
        {"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "anna"}},
        {"id": 2, "state": "APPROVED", "user": {"login": "anna"}},
        {"id": 3, "state": "CHANGES_REQUESTED", "user": {"login": "boris"}, "body": "Add a test"},
        {"id": 4, "state": "APPROVED", "user": {"login": "ivan"}},
        {"id": 5, "state": "DISMISSED", "user": {"login": "ivan"}},
    ]
    responses = {
        path: {"title": "Notes", "state": "open", "merged": False, "draft": False},
        f"{path}/reviews": reviews,
        f"{path}/comments": [],
        "/repos/example/notes/issues/1/comments": [],
    }
    monkeypatch.setattr(github, "_read", Mock(side_effect=lambda path, deadline, **kw: responses[path]))

    answer = validate_answer(agent.answer("Кто запросил правки в PR #1?", []))

    assert "**Одобрили** · anna." in answer.content
    assert "**Запросили правки** · boris." in answer.content
    assert "ivan" not in answer.content
    assert "Add a test" in answer.content
    assert [source.url.split("#")[-1] for source in answer.sources[1:]] == [
        "pullrequestreview-2", "pullrequestreview-3",
    ]

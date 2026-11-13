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

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete

from agent import leave_flow
from agent.leave_store import LeaveStore, leave_operations
from agent.schemas import AgentError, Deadline, GitHubRequest
from agent.service import Agent
from agent.tool_results import jira_for_demo_user
from agent.tools import github
from agent.tools.jira_leave import LeaveRequest


@pytest.mark.parametrize("only_failures", [False, True])
def test_github_checks_are_from_the_pr_head_and_keep_provider_links(monkeypatch, only_failures):
    demo_user = uuid4()
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "fixture/demo")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "fixture-intern")
    sha = "a" * 40
    checks_url = "https://github.com/fixture/demo/runs/11"
    responses = {
        "/repos/fixture/demo/pulls/7": {"head": {"sha": sha}},
        f"/repos/fixture/demo/commits/{sha}/check-runs": {
            "check_runs": [
                {
                    "id": 11,
                    "name": "fixture unit",
                    "status": "completed",
                    "conclusion": "failure",
                    "html_url": checks_url,
                },
                {"id": 12, "name": "fixture lint", "status": "completed", "conclusion": "success"},
                {"id": 13, "name": "fixture build", "status": "in_progress", "conclusion": None},
            ],
            "total_count": 3,
        },
    }
    monkeypatch.setattr(github, "_read", lambda path, deadline, **params: responses[path])
    request = GitHubRequest(number=7, checks=True, failed_checks_only=only_failures)
    answer = github.read_github_for_demo_user(demo_user, demo_user, request, Deadline.after(5))
    assert answer.status == "answered"
    assert "fixture unit" in answer.content
    assert ("fixture lint" in answer.content) is not only_failures
    assert ("fixture build" in answer.content) is not only_failures
    assert checks_url in {source.url for source in answer.sources}


def test_unlinked_user_cannot_use_demo_integrations(monkeypatch):
    user, demo_user = uuid4(), uuid4()
    read = Mock(side_effect=AssertionError("Foreign profile must not query GitHub"))
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "fixture/demo")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "fixture-intern")
    monkeypatch.setattr(github, "_read", read)
    request = GitHubRequest(number=7)
    with pytest.raises(AgentError) as failure:
        github.read_github_for_demo_user(user, demo_user, request, Deadline.after(5))
    assert failure.value.code == "GITHUB_CONFIGURATION_ERROR"
    read.assert_not_called()

    with pytest.raises(AgentError) as failure:
        jira_for_demo_user(user, demo_user, Deadline.after(5))
    assert failure.value.code == "JIRA_FORBIDDEN"


@pytest.fixture
def leave_draft(database_url):
    engine = create_engine(database_url)
    user, origin = uuid4(), uuid4()
    payload = {"summary": "Тестовое отсутствие", "kind_id": "fixture"}
    store = LeaveStore(engine)
    draft = store.draft(user, origin, payload, "test-binding")
    try:
        yield engine, user, draft, payload
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(leave_operations).where(leave_operations.c.user_id == str(user))
            )
        engine.dispose()


def test_confirmed_leave_is_sent_only_once_across_agent_instances(config, leave_draft, monkeypatch):
    engine, user, draft, payload = leave_draft
    remote = LeaveRequest(
        key="DEMO-7",
        summary=payload["summary"],
        status="Открыто",
        url="https://jira.example.test/browse/DEMO-7",
        fields={},
    )
    send = Mock(return_value=remote)
    tools = SimpleNamespace(validate_leave_request=Mock(), create_leave_request=send)
    monkeypatch.setattr(leave_flow, "leave_tools", lambda agent, deadline: tools)
    monkeypatch.setattr(leave_flow, "binding", lambda tools: "test-binding")
    model = Mock()

    for _ in range(2):
        store = LeaveStore(engine)
        agent = Agent(
            config,
            connect=engine.begin,
            llm=model,
            user_id=user,
            leave_store=store,
            trusted_leave_action={"decision": "confirm", "draft_id": draft["id"]},
        )
        result = agent.answer("Подтвердить тестовую заявку", [])
        assert result.status == "answered"
        assert remote.key in result.content
        assert {source.url for source in result.sources} == {remote.url}

    send.assert_called_once_with(**payload)
    assert store.load(user, draft["id"])["state"] == "succeeded"
    assert not model.mock_calls


def test_cancelled_leave_cannot_be_submitted(config, leave_draft, monkeypatch):
    engine, user, draft, _ = leave_draft
    send = Mock(side_effect=AssertionError("Cancelled draft must not be sent"))
    monkeypatch.setattr(
        leave_flow,
        "leave_tools",
        lambda agent, deadline: SimpleNamespace(create_leave_request=send),
    )
    store = LeaveStore(engine)
    for decision in ("cancel", "confirm"):
        result = Agent(
            config,
            connect=engine.begin,
            llm=Mock(),
            user_id=user,
            leave_store=store,
            trusted_leave_action={"decision": decision, "draft_id": draft["id"]},
        ).answer("Операция с тестовой заявкой", [])
        assert result.status == "answered"
        assert result.sources == []
    send.assert_not_called()
    assert store.load(user, draft["id"])["state"] == "cancelled"


def test_model_cannot_authorize_sending_an_existing_draft(config):
    from agent.leave_preparation import prepare_leave
    from agent.schemas import LeaveRequest as LeaveAction
    from agent.schemas import PreparedQuery

    question = "Какие данные ещё нужны?"
    model = Mock()
    model.structured.return_value = PreparedQuery(
        query=question,
        intent="leave",
        leave=LeaveAction(action="confirm", confirmation_id=uuid4().hex),
    )

    prepared = prepare_leave(question, [], model, config, Deadline.after(5))

    assert prepared.needs_clarification
    assert prepared.leave.action != "confirm"
    assert not prepared.leave.confirmation_id

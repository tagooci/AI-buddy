from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

import agent.graph as graph
from agent.config import AgentConfig
from agent.schemas import AgentAnswer, LeaveRequest, PreparedQuery, ToolSelection, UnderstoodRequest
from agent.service import Agent


@pytest.fixture
def agent():
    cfg = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )

    def respond(prompt, payload, schema, deadline):
        if schema is UnderstoodRequest:
            return UnderstoodRequest(
                question=payload["question"], required_facts=["Параметры заявки"]
            )
        if schema is ToolSelection:
            return ToolSelection(tool="manage_leave")
        raise AssertionError("Unexpected model call")

    return Agent(
        cfg,
        user_id=uuid4(),
        operation_id=uuid4(),
        llm=SimpleNamespace(structured=Mock(side_effect=respond)),
        connect=Mock(side_effect=AssertionError("Document search must not run")),
    )


def test_leave_capability_is_executed_without_changing_search(agent, monkeypatch):
    extract = Mock(
        return_value=PreparedQuery(
            query="Создать заявку", intent="leave", leave=LeaveRequest(action="draft")
        )
    )
    execute = Mock(
        return_value=AgentAnswer(
            content="Подтвердите заявку.", status="needs_clarification", sources=[], basis="tools"
        )
    )
    monkeypatch.setattr(graph, "prepare_leave", extract)
    monkeypatch.setattr(graph, "run_leave", execute)
    assert agent.answer("Хочу оформить отсутствие", []).status == "needs_clarification"
    assert execute.call_args.args[1].action == "draft"
    agent.connect.assert_not_called()


def test_trusted_confirmation_does_not_pass_through_model(agent, monkeypatch):
    agent.trusted_leave_action = {"decision": "confirm", "draft_id": "a" * 32}
    execute = Mock(
        return_value=AgentAnswer(content="Отправлено", status="answered", sources=[], basis="tools")
    )
    monkeypatch.setattr(graph, "run_leave", execute)
    assert agent.answer("Отправить заявку", []).status == "answered"
    assert execute.call_args.args[1].confirmation_id == "a" * 32
    agent.llm.structured.assert_not_called()


def test_model_cannot_authorize_submission(agent):
    from agent.leave_preparation import prepare_leave

    agent.llm.structured.return_value = PreparedQuery(
        query="Подготовить",
        intent="leave",
        leave=LeaveRequest(action="confirm", confirmation_id="b" * 32),
    )
    agent.llm.structured.side_effect = None
    from agent.schemas import Deadline

    result = prepare_leave(
        "Проверь заявку на отпуск", [], agent.llm, agent.config, Deadline.after(30)
    )
    assert result.needs_clarification
    assert result.leave.action != "confirm"


def test_leave_dispatch_guard_survives_duplicate_confirmation():
    import os

    from sqlalchemy import create_engine

    from agent.leave_store import LeaveStore

    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL required")
    engine = create_engine(url)
    try:
        store = LeaveStore(engine)
        user, origin = uuid4(), uuid4()
        row = store.draft(user, origin, {"summary": "Test request"}, "test-binding")
        assert (
            store.draft(user, origin, {"summary": "Replacement"}, "test-binding")["id"] == row["id"]
        )
        assert store.claim(user, row["id"])
        assert not store.claim(user, row["id"])
        assert store.load(user, row["id"])["state"] == "sending"
        assert store.cancel(user, row["id"])["state"] == "sending"
    finally:
        engine.dispose()

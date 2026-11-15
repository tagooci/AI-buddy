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


def test_explicit_request_and_kind_reply_stay_in_leave_draft(agent, monkeypatch):
    from agent.schemas import HistoryMessage

    question = "я хочу взять отгул 19 ноября"
    extracted = PreparedQuery(
        query=question,
        intent="documents",
        leave=LeaveRequest(
            action="fields",
            summary="Отгул 19 ноября",
        ),
    )
    agent.llm.structured.side_effect = None
    agent.llm.structured.return_value = extracted
    agent.leave_store = SimpleNamespace(collecting=Mock(return_value=None))
    execute = Mock(
        return_value=AgentAnswer(
            content="Уточните данные заявки.",
            status="needs_clarification",
            sources=[],
            basis="tools",
        )
    )
    monkeypatch.setattr(graph, "run_leave", execute)

    assert agent.answer(question, []).status == "needs_clarification"
    first = execute.call_args.args[1]
    assert (first.action, first.fresh, first.summary) == ("draft", True, "Отгул 19 ноября")
    assert agent.llm.structured.call_args.args[1]["question"] == question
    agent.llm.structured.assert_called_once()

    agent.leave_store.collecting.return_value = {"payload": {"summary": first.summary}}
    agent.llm.structured.reset_mock()
    history = [HistoryMessage(role="user", content=question)]
    assert agent.answer("учебный отпуск", history).status == "needs_clarification"
    reply = execute.call_args.args[1]
    assert (reply.action, reply.fresh, reply.kind) == ("draft", False, "учебный отпуск")
    assert not reply.confirmation_id
    agent.llm.structured.assert_not_called()
    agent.connect.assert_not_called()


def test_leave_policy_question_still_uses_normal_routing_during_draft(agent, monkeypatch):
    agent.leave_store = SimpleNamespace(collecting=Mock(return_value={"payload": {}}))
    prepare = Mock(
        return_value=PreparedQuery(
            query="правила",
            needs_clarification=True,
            clarification="О каком правиле вопрос?",
        )
    )
    monkeypatch.setattr(graph, "prepare", prepare)
    result = agent.answer("Какие правила учебного отпуска?", [])
    assert result.status == "needs_clarification"
    prepare.assert_called_once()


@pytest.mark.parametrize(
    ("period", "offset"),
    [
        ("19 ноября с 9 утра до 18 вечера", "+01:00"),
        ("19 ноября с 9:00 до 18:00 по московскому времени", "+03:00"),
    ],
)
def test_draft_accepts_same_day_period_without_model(agent, monkeypatch, period, offset):
    from datetime import datetime

    agent.leave_store = SimpleNamespace(
        collecting=Mock(return_value={"payload": {"kind": "учебный отпуск"}})
    )
    profile = Mock(return_value={"timeZone": "Europe/Zurich"})
    agent.jira_factory = lambda deadline: SimpleNamespace(client=SimpleNamespace(myself=profile))
    monkeypatch.setattr(
        "agent.leave_preparation.datetime",
        Mock(
            side_effect=datetime,
            now=Mock(return_value=datetime(2026, 11, 15)),
        ),
    )
    execute = Mock(
        return_value=AgentAnswer(
            content="Проверьте черновик.",
            status="needs_clarification",
            sources=[],
            basis="tools",
        )
    )
    monkeypatch.setattr(graph, "run_leave", execute)
    assert agent.answer(period, []).content == "Проверьте черновик."
    request = execute.call_args.args[1]
    assert request.action == "draft" and not request.fresh
    assert request.starts_at == f"2026-11-19T09:00:00{offset}"
    assert request.ends_at == f"2026-11-19T18:00:00{offset}"
    agent.llm.structured.assert_not_called()
    assert profile.call_count == int(offset == "+01:00")

from dataclasses import replace
from unittest.mock import Mock

import pytest

from agent.leave_preparation import prepare_leave
from agent.schemas import AgentError, Deadline, HistoryMessage, LeaveRequest, PreparedQuery


@pytest.mark.parametrize(
    ("question", "action", "key"),
    [
        ("Продолжим черновик заявки?", "resume_draft", ""),
        ("Удали все мои черновики на отпуск!", "delete_drafts", ""),
        ("Какие есть черновики заявок?", "drafts", ""),
        ("Оформи новую заявку на отпуск", "draft", ""),
        ("Покажи все заявки на отпуск", "my_requests", ""),
        ("Проверь отправку заявки на отпуск", "recover", ""),
        ("Почему отклонили заявку DEMO-17?", "refusal", "DEMO-17"),
        ("Покажи последнюю заявку", "latest", ""),
        ("Подготовь заявку на основе отклонённой DEMO-17", "revise_refused", "DEMO-17"),
        ("Сколько у меня заявок на отпуск?", "count", ""),
        ("Какие виды отпуска доступны?", "fields", ""),
    ],
)
def test_unambiguous_leave_intent_retains_action_and_ticket(config, question, action, key):
    model = Mock()
    prepared = prepare_leave(question, [], model, config, Deadline.after(5))
    assert (prepared.intent, prepared.leave.action, prepared.leave.issue_key) == (
        "leave",
        action,
        key,
    )
    assert not model.mock_calls


def test_new_leave_uses_server_timezone_and_ignores_previous_draft(config):
    model = Mock()
    question = "Оформи отпуск 2 мая с 09:00 до 18:00"
    model.structured.return_value = PreparedQuery(
        query=question,
        intent="leave",
        leave=LeaveRequest(action="confirm", confirmation_id="a" * 32, issue_key="DEMO-1"),
    )
    result = prepare_leave(
        question,
        [HistoryMessage(role="user", content="Старая заявка")],
        model,
        replace(config, query_rewrite_enabled=False),
        Deadline.after(5),
        lambda: {"timeZone": "Europe/Zurich"},
        lambda: {"payload": {"summary": "Старое"}},
    )
    payload = model.structured.call_args.args[1]
    assert payload["history"] == []
    assert payload["runtime"]["timezone"] == "Europe/Zurich"
    assert "saved_draft" not in payload["runtime"]
    assert result.leave.action == "draft" and result.leave.fresh
    assert not result.leave.confirmation_id and not result.leave.issue_key


def test_bad_leave_extraction_prompts_for_fields_and_never_guesses_timezone(config):
    model = Mock()
    model.structured.side_effect = AgentError("INVALID_AGENT_RESPONSE", "synthetic")
    result = prepare_leave(
        "Можно отгул в четверг?",
        [],
        model,
        config,
        Deadline.after(5),
        lambda: {"timeZone": "Invalid/Location"},
        lambda: {"payload": {"summary": "Тест"}},
    )
    assert result.needs_clarification and result.intent == "leave"
    assert "часовой пояс" in result.clarification
    runtime = model.structured.call_args.args[1]["runtime"]
    assert "timezone" not in runtime
    assert runtime["saved_draft"] == {"summary": "Тест"}

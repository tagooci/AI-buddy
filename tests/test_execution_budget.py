from threading import Event
from time import monotonic

import pytest

from agent.execution import ReadExecutor
from agent.schemas import AgentError, Deadline


def test_hung_read_returns_on_deadline_and_keeps_its_slot():
    executor = ReadExecutor(workers=1)
    release = Event()
    entered = Event()

    def blocked():
        entered.set()
        release.wait(3)

    start = monotonic()
    try:
        with pytest.raises(AgentError) as timed_out:
            executor.run(blocked, Deadline.after(.05))
        assert timed_out.value.code == "AGENT_TIMEOUT"
        assert entered.is_set()
        assert monotonic() - start < .5
        with pytest.raises(AgentError) as busy:
            executor.run(lambda: None, Deadline.after(1))
        assert busy.value.code == "AGENT_BUSY"
    finally:
        release.set()
        executor.pool.shutdown(wait=True)


def test_rerank_budget_does_not_consume_whole_answer_deadline():
    executor = ReadExecutor(workers=1)
    release = Event()
    start = monotonic()
    try:
        with pytest.raises(AgentError):
            executor.run(lambda: release.wait(3), Deadline.after(2), maximum=.05)
        assert monotonic() - start < .5
    finally:
        release.set()
        executor.pool.shutdown(wait=True)


def test_slow_tool_does_not_consume_budget_of_independent_tasks(monkeypatch):
    from types import SimpleNamespace

    import agent.graph as graph
    from agent.config import AgentConfig
    from agent.schemas import JiraRequest, RequestTask, UnderstoodRequest
    from agent.service import Agent

    release = Event()
    config = AgentConfig(
        database_url="postgresql://unused", llm_base_url="http://localhost/v1",
        llm_model="test", embedding_base_url="http://localhost/v1",
        embedding_model="test", embedding_dimensions=2, answer_timeout=2, tool_timeout=.05,
    )
    def model(prompt, payload, schema, deadline):
        assert schema is UnderstoodRequest
        return UnderstoodRequest(
            question="Задачи и команда", required_facts=["задачи", "команда"],
            tasks=[
                RequestTask(question="Задачи", required_facts=["задачи"],
                            tool="read_jira", jira=JiraRequest(), response_kind="list"),
                RequestTask(question="Команда", required_facts=["команда"],
                            tool="get_my_team", response_kind="list"),
            ],
        )
    def slow_read(agent, request, deadline):
        assert deadline.remaining() <= config.tool_timeout
        release.wait(2)
        return []
    monkeypatch.setattr(graph, "read_jira", slow_read)
    monkeypatch.setattr(graph, "read_team", lambda *a: [
        {"id": "T1", "kind": "team", "data": {"teams": [
            {"name": "Команда", "members": [{"name": "Анна", "role": "Разработчик"}]},
        ]}},
    ])
    started = monotonic()
    try:
        answer = Agent(config, llm=SimpleNamespace(structured=model),
                       connect=lambda: None).answer("Задачи и команда", [])
        assert monotonic() - started < 1
        assert answer.task_results[0].error_code == "AGENT_TIMEOUT"
        assert answer.task_results[1].state == "complete"
        assert "Анна" in answer.content
    finally:
        release.set()

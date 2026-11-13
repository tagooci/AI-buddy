from types import SimpleNamespace

from agent.config import AgentConfig
from agent.schemas import RequestTask, ToolSelection, UnderstoodRequest
from agent.service import Agent


def test_tasks_and_team_are_complete_lists_without_generation(monkeypatch):
    import agent.graph as graph

    calls = []

    def structured(prompt, payload, schema, deadline):
        calls.append(schema.__name__)
        if schema is UnderstoodRequest:
            return UnderstoodRequest(
                question="Задачи и команда",
                required_facts=["задачи", "команда"],
                tasks=[
                    RequestTask(
                        question="Мои задачи", required_facts=["список"], response_kind="list"
                    ),
                    RequestTask(
                        question="Моя команда", required_facts=["состав"], response_kind="list"
                    ),
                ],
            )
        if schema is ToolSelection:
            return ToolSelection(
                tool="read_jira" if payload["task"]["question"] == "Мои задачи" else "get_my_team"
            )
        raise AssertionError("Listing must not call review or generation")

    cfg = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    agent = Agent(cfg, llm=SimpleNamespace(structured=structured), connect=lambda: None)
    monkeypatch.setattr(
        graph,
        "read_jira",
        lambda *a: [
            {"id": "J1", "kind": "jira", "data": {"has_more": True}},
            {
                "id": "J2",
                "kind": "jira_task",
                "data": {"key": "SCRUM-1", "summary": "Добавить поиск", "status": "В работе"},
            },
        ],
    )
    monkeypatch.setattr(
        graph,
        "read_team",
        lambda *a: [
            {
                "id": "T1",
                "kind": "team",
                "data": {
                    "teams": [
                        {"name": "Платформа", "members": [{"name": "Илья", "role": "Тимлид"}]}
                    ]
                },
            }
        ],
    )
    answer = agent.answer("какие задачи и кто в команде", [])
    assert "SCRUM-1" in answer.content and "Добавить поиск" in answer.content
    assert "В работе" in answer.content and "Илья — Тимлид" in answer.content
    assert "есть ещё задачи" in answer.content
    assert "1. Мои задачи" not in answer.content
    assert [r.state for r in answer.task_results] == ["complete", "complete"]
    assert calls == ["UnderstoodRequest", "ToolSelection", "ToolSelection"]

from types import SimpleNamespace
from unittest.mock import Mock

from agent.config import AgentConfig
from agent.schemas import (
    AgentError,
    EvidenceReview,
    GenerationResult,
    RequestTask,
    ToolSelection,
    UnderstoodRequest,
)
from agent.service import Agent


def test_compound_request_preserves_success_when_other_source_fails(monkeypatch):
    import agent.graph as graph

    calls = []

    def structured(prompt, payload, schema, deadline):
        if schema is UnderstoodRequest:
            return UnderstoodRequest(
                question="Команда и задачи",
                required_facts=["команда", "задачи"],
                tasks=[
                    RequestTask(question="Команда", required_facts=["участники"]),
                    RequestTask(question="Задачи", required_facts=["назначения"]),
                ],
            )
        if schema is ToolSelection:
            if calls:
                assert payload["task"]["runtime"]["records"][0]["id"] == "T1"
                assert payload["task"]["runtime"]["prior_results"][0]["status"] == "answered"
            calls.append(payload["task"]["question"])
            return ToolSelection(tool="get_my_team" if len(calls) == 1 else "read_jira")
        if schema is EvidenceReview:
            return EvidenceReview(verdict="sufficient", reason="Есть данные")
        if schema is GenerationResult:
            return GenerationResult(content="Илья — тимлид.", status="answered", source_ids=["T1"])
        raise AssertionError(schema)

    cfg = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    agent = Agent(cfg, llm=SimpleNamespace(structured=structured), connect=lambda: None)
    monkeypatch.setattr(graph, "read_team", lambda *a: [{"id": "T1", "data": {"name": "Илья"}}])
    monkeypatch.setattr(
        graph, "read_jira", Mock(side_effect=AgentError("JIRA_UNAVAILABLE", "Jira недоступна"))
    )
    answer = agent.answer("Кто в команде и какие задачи?", [])
    assert calls == ["Команда", "Задачи"]
    assert "Илья" in answer.content
    assert "не удалось получить данные о задачах" in answer.content
    assert answer.status == "answered"
    assert answer.task_results[1].state == "unavailable"
    assert answer.task_results[1].error_code == "JIRA_UNAVAILABLE"


def test_board_tasks_resolves_single_board_without_asking_for_id():
    from uuid import uuid4

    from agent.schemas import JiraRequest
    from agent.tool_results import read_jira

    tools = Mock()
    tools.list_boards.return_value = SimpleNamespace(items=[SimpleNamespace(id=1)], has_more=False)
    tools.get_board_tasks.return_value.model_dump.return_value = {"items": [], "has_more": False}
    agent = SimpleNamespace(
        user_id=uuid4(),
        jira_factory=lambda _: tools,
        config=SimpleNamespace(context_max_chars=18000),
    )
    from agent.schemas import Deadline

    records = read_jira(
        agent, JiraRequest(action="board_tasks", board_name="SCRUM"), Deadline.after(10)
    )
    tools.list_boards.assert_called_once_with(name="SCRUM", limit=50)
    tools.get_board_tasks.assert_called_once_with(1, limit=20)
    assert records[0]["data"]["returned_count"] == 0


def test_multiple_boards_produce_explicit_choice_before_model_review(monkeypatch):
    # Reuse the complete graph: a choice must survive even if the model would reject evidence.
    from langgraph.checkpoint.memory import InMemorySaver

    import agent.graph as graph
    from agent.schemas import Deadline, JiraRequest

    cfg = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    agent = Agent(cfg, connect=lambda: None, llm=SimpleNamespace())
    g = graph.build_graph(agent, InMemorySaver(), Deadline.after(10))
    config = {"configurable": {"thread_id": "choices"}}
    g.update_state(
        config,
        {
            "question": "задачи доски",
            "task": {"question": "задачи доски"},
            "history": [],
            "prepared": {"intent": "jira", "jira": JiraRequest().model_dump()},
            "tool_records": [
                {
                    "id": "J1",
                    "kind": "board_choices",
                    "data": {"items": [{"name": "Разработка"}, {"name": "Поддержка"}]},
                }
            ],
        },
        as_node="jira_read",
    )
    answer = graph.drive_graph(g, "choices", "", [])
    assert answer.status == "needs_clarification"
    assert "Разработка" in answer.content and "Поддержка" in answer.content
    assert answer.task_results[0].state == "needs_input"


def test_failed_dependency_skips_tool_execution():
    from langgraph.checkpoint.memory import InMemorySaver

    from agent.graph import build_graph, drive_graph
    from agent.schemas import Deadline

    cfg = AgentConfig(
        database_url="postgresql://unused", llm_base_url="http://localhost/v1",
        llm_model="test", embedding_base_url="http://localhost/v1",
        embedding_model="test", embedding_dimensions=2,
    )
    llm = Mock()
    graph = build_graph(Agent(cfg, llm=llm, connect=lambda: None),
                        InMemorySaver(), Deadline.after(10))
    failed = {"content": "Jira недоступна", "status": "insufficient_context",
              "sources": [], "basis": "tools"}
    tasks = [
        RequestTask(question="Мои задачи", required_facts=["задачи"]).model_dump(),
        RequestTask(question="Инструкции по выбранной задаче", required_facts=["инструкции"],
                    depends_on=[0]).model_dump(),
    ]
    graph.update_state(
        {"configurable": {"thread_id": "dependency"}},
        {"question": "Задачи и инструкции", "history": [], "task": tasks[1],
         "tasks": tasks, "task_index": 1, "results": [failed]},
        as_node="understand_request",
    )
    answer = drive_graph(graph, "dependency", "", [])
    assert "не хватает результата" in answer.content
    assert "Мои задачи" in answer.content
    llm.structured.assert_not_called()


def test_dependency_plan_rejects_cycles_and_missing_tasks():
    import pytest
    from pydantic import ValidationError

    for dependencies in ([0], [-1], [2]):
        with pytest.raises(ValidationError):
            UnderstoodRequest(
                question="План", required_facts=["результат"],
                tasks=[RequestTask(question="Шаг", required_facts=["данные"],
                                   depends_on=dependencies)],
            )


def test_partial_synthesis_uses_available_evidence_and_reports_missing_steps():
    from langgraph.checkpoint.memory import InMemorySaver

    from agent.graph import build_graph, drive_graph
    from agent.schemas import Deadline

    tasks = [
        RequestTask(question="Мои задачи", required_facts=["задачи"]),
        RequestTask(question="Моя команда", required_facts=["наставник"]),
        RequestTask(question="Повестка", required_facts=["план"], mode="synthesize",
                    depends_on=[0, 1]),
    ]
    llm = Mock()
    def synthesize(prompt, payload, schema, deadline):
        assert payload["missing_dependencies"] == ["Мои задачи"]
        assert [r["id"] for r in payload["RECORDS"]] == ["step1_T1"]
        return GenerationResult(content="Обсудите план с Анной. Jira недоступна.",
                                status="answered", source_ids=["step1_T1"])
    llm.structured.side_effect = synthesize
    cfg = AgentConfig(
        database_url="postgresql://unused", llm_base_url="http://localhost/v1",
        llm_model="test", embedding_base_url="http://localhost/v1",
        embedding_model="test", embedding_dimensions=2,
    )
    graph = build_graph(Agent(cfg, llm=llm, connect=lambda: None),
                        InMemorySaver(), Deadline.after(5))
    results = [
        {"content": "Jira недоступна", "status": "insufficient_context",
         "sources": [], "basis": "tools"},
        {"content": "Анна — наставник", "status": "answered", "sources": [], "basis": "tools"},
    ]
    graph.update_state(
        {"configurable": {"thread_id": "partial-synthesis"}},
        {"question": "Повестка", "history": [], "task": tasks[2].model_dump(),
         "tasks": [t.model_dump() for t in tasks], "task_index": 2, "results": results,
         "task_evidence": [[], [{"id": "T1", "kind": "team", "data": {
             "teams": [{"name": "Платформа", "members": [{"name": "Анна"}]}]}}]]},
        as_node="understand_request",
    )
    answer = drive_graph(graph, "partial-synthesis", "", [])
    assert "Обсудите план" in answer.content
    assert "Jira недоступна" in answer.content
    llm.structured.assert_called_once()

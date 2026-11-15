from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import agent.graph as rag
from agent.config import AgentConfig
from agent.schemas import (
    EvidenceReview,
    GenerationResult,
    HistoryMessage,
    SearchCandidate,
    SearchQuery,
    ToolSelection,
    UnderstoodRequest,
)
from agent.service import Agent


@pytest.fixture
def scenario(monkeypatch):
    def make(
        *,
        selected=("get_my_team",),
        verdicts=("sufficient",),
        resolved="Проверить состав команды",
        records=True,
    ):
        calls = []
        selections, reviews = deque(selected), deque(verdicts)

        def structured(prompt, payload, schema, deadline):
            calls.append((schema, payload))
            if schema is UnderstoodRequest:
                return UnderstoodRequest(
                    question=resolved, required_facts=["Состав и роли участников"]
                )
            if schema is ToolSelection:
                return ToolSelection(tool=selections.popleft())
            if schema is SearchQuery:
                return SearchQuery(query=payload["question"])
            if schema is EvidenceReview:
                return EvidenceReview(
                    verdict=reviews.popleft(),
                    reason="Оценка области данных",
                    clarification="Какого из двух участников вы имеете в виду?",
                )
            if schema is GenerationResult:
                return GenerationResult(
                    content="В доступной команде есть Дмитрий, backend-разработчик.",
                    status="answered",
                    source_ids=["T1"],
                )
            raise AssertionError(schema)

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
            llm=SimpleNamespace(structured=Mock(side_effect=structured)),
            connect=lambda: None,
            embeddings=SimpleNamespace(
                embed=Mock(side_effect=lambda qs, _: [[1.0, 0.0]] * len(qs))
            ),
        )
        team = Mock(
            return_value=[
                {
                    "id": "T1",
                    "kind": "team",
                    "data": {
                        "teams": [
                            {
                                "members": [
                                    {
                                        "id": "dmitry",
                                        "name": "Дмитрий",
                                        "role": "Backend-разработчик",
                                    }
                                ]
                            }
                        ]
                    },
                }
            ]
        )
        monkeypatch.setattr(rag, "read_team", team)
        monkeypatch.setattr("agent.search.retrieval.ensure_index", lambda *a: None)
        candidate = SearchCandidate(
            id=uuid4(),
            document_id=uuid4(),
            title="Матрица компетенций",
            document_path="matrix.md",
            section="Backend",
            content="Описание компетенций",
            url="https://example.com/matrix",
            version="1",
        )
        lexical = Mock(return_value=[candidate] if records else [])
        monkeypatch.setattr("agent.search.retrieval.lexical_search", lexical)
        monkeypatch.setattr("agent.search.retrieval.semantic_search", lambda *a: [])
        monkeypatch.setattr(rag, "rerank", lambda q, items, *a: items)
        monkeypatch.setattr(
            rag,
            "build_context",
            lambda *a: (
                (
                    [{"id": "S1", "content": "Описание компетенций backend-разработчика"}]
                    if records
                    else []
                ),
                {},
            ),
        )
        return agent, calls, team, lexical

    return make


def test_indirect_people_question_uses_tool_descriptions(scenario):
    agent, calls, team, _ = scenario(resolved="Есть ли backend-разработчик Дима в моей команде?")
    result = agent.answer("У нас есть backend разработчик Дима?", [])
    assert result.status == "answered"
    team.assert_called_once()
    agent.embeddings.embed.assert_not_called()
    selection = next(payload for schema, payload in calls if schema is ToolSelection)
    assert {tool["name"] for tool in selection["tools"]} == {
        "get_my_team",
        "manage_leave",
        "read_jira",
        "read_github",
        "search_documents",
        "read_conversation",
        "read_onboarding",
    }
    assert selection["task"]["required_facts"] == ["Состав и роли участников"]


def test_followup_is_resolved_before_tool_selection_and_generation(scenario):
    standalone = "Есть ли в моей команде backend-разработчик Дима?"
    agent, calls, team, _ = scenario(resolved=standalone)
    history = [
        HistoryMessage(role="user", content="У нас есть backend разработчик Дима?"),
        HistoryMessage(role="assistant", content="В документах есть только матрица компетенций."),
    ]
    agent.answer("Я имею в виду в команде", history)
    understand_payload = calls[0][1]
    assert understand_payload["history"][0]["content"] == history[0].content
    assert understand_payload["history"][1]["content"] == history[1].content
    assert (
        next(p for schema, p in calls if schema is ToolSelection)["task"]["question"] == standalone
    )
    assert next(p for schema, p in calls if schema is GenerationResult)["question"] == standalone
    team.assert_called_once()


@pytest.mark.parametrize("records", [True, False])
def test_irrelevant_or_empty_documents_trigger_one_tool_reselection(scenario, records):
    agent, calls, team, lexical = scenario(
        selected=("search_documents", "get_my_team"),
        verdicts=("wrong_source", "sufficient"),
        records=records,
    )
    result = agent.answer("У нас есть backend разработчик Дима?", [])
    assert result.basis == "tools"
    assert result.sources == []
    team.assert_called_once()
    assert lexical.call_count >= 1
    selectors = [p for schema, p in calls if schema is ToolSelection]
    assert len(selectors) == 2
    assert selectors[1]["previous_tools"] == ["search_documents"]
    assert selectors[1]["feedback"]["verdict"] == "wrong_source"
    assert sum(schema is UnderstoodRequest for schema, _ in calls) == 1
    generated = next(p for schema, p in calls if schema is GenerationResult)
    assert all(r["id"].startswith("T") for r in generated["RECORDS"])


def test_reselection_is_bounded(scenario):
    agent, calls, team, _ = scenario(
        selected=("search_documents", "get_my_team"), verdicts=("wrong_source", "wrong_source")
    )
    result = agent.answer("Вопрос", [])
    assert result.status == "insufficient_context"
    assert sum(schema is ToolSelection for schema, _ in calls) == 2
    assert not any(schema is GenerationResult for schema, _ in calls)
    team.assert_called_once()


def test_same_tool_cannot_be_executed_twice(scenario):
    agent, calls, team, _ = scenario(
        selected=("get_my_team", "get_my_team"), verdicts=("wrong_source",)
    )
    assert agent.answer("Вопрос", []).status == "insufficient_context"
    team.assert_called_once()


def test_ambiguous_people_require_clarification(scenario):
    agent, calls, team, _ = scenario(verdicts=("ambiguous",))
    result = agent.answer("Вопрос о человеке", [])
    assert result.status == "needs_clarification"
    assert "двух" in result.content
    assert not any(schema is GenerationResult for schema, _ in calls)
    team.assert_called_once()


def test_pause_before_review_does_not_repeat_tool_read(scenario):
    from agent.schemas import Deadline

    agent, calls, team, _ = scenario()
    saver = InMemorySaver()
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    config = {"configurable": {"thread_id": "semantic-resume"}}
    assert (
        rag.drive_graph(
            graph,
            "semantic-resume",
            "Вопрос",
            [],
            lambda: graph.get_state(config).next == ("review_evidence",),
        )
        is None
    )
    team.assert_called_once()
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    assert rag.drive_graph(graph, "semantic-resume", "ignored", []).status == "answered"
    team.assert_called_once()
    assert sum(schema is UnderstoodRequest for schema, _ in calls) == 1


def test_disabling_search_rewrite_keeps_semantic_tool_selection(scenario):
    from dataclasses import replace

    agent, calls, team, _ = scenario()
    agent.config = replace(agent.config, query_rewrite_enabled=False)
    assert agent.answer("Необычная формулировка", []).status == "answered"
    assert any(schema is ToolSelection for schema, _ in calls)
    assert not any(schema is SearchQuery for schema, _ in calls)
    team.assert_called_once()


def test_empty_documents_cannot_be_accepted_as_sufficient(scenario):
    agent, calls, _, _ = scenario(
        selected=("search_documents",), verdicts=("sufficient",), records=False
    )
    assert agent.answer("Вопрос", []).status == "insufficient_context"
    assert not any(schema is GenerationResult for schema, _ in calls)


def test_reselection_count_and_feedback_survive_resume(scenario):
    from agent.schemas import Deadline

    agent, calls, team, lexical = scenario(
        selected=("search_documents", "get_my_team"), verdicts=("wrong_source", "sufficient")
    )
    saver = InMemorySaver()
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    config = {"configurable": {"thread_id": "retry-resume"}}

    def paused():
        state = graph.get_state(config)
        return state.next == ("prepare",) and state.values.get("reselections") == 1

    assert rag.drive_graph(graph, "retry-resume", "Вопрос", [], paused) is None
    reads = lexical.call_count
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    assert rag.drive_graph(graph, "retry-resume", "ignored", []).status == "answered"
    assert lexical.call_count == reads
    team.assert_called_once()
    state = graph.get_state(config).values
    assert state["reselections"] == 1
    assert state["attempted_tools"] == ["search_documents", "get_my_team"]


def test_postgres_reselection_feedback_survives_reconnection(scenario):
    import os

    from langgraph.checkpoint.postgres import PostgresSaver

    from agent.schemas import Deadline

    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    dsn = url.replace("postgresql+psycopg://", "postgresql://", 1)
    agent, calls, team, lexical = scenario(
        selected=("search_documents", "get_my_team"), verdicts=("wrong_source", "sufficient")
    )
    thread = str(uuid4())
    config = {"configurable": {"thread_id": thread}}
    with PostgresSaver.from_conn_string(dsn) as saver:
        graph = rag.build_graph(agent, saver, Deadline.after(30))

        def paused():
            state = graph.get_state(config)
            return state.next == ("prepare",) and state.values.get("reselections") == 1

        assert rag.drive_graph(graph, thread, "Вопрос", [], paused) is None
    reads = lexical.call_count
    # Use a fresh database connection and freshly compiled graph, as after a process restart.
    with PostgresSaver.from_conn_string(dsn) as saver:
        graph = rag.build_graph(agent, saver, Deadline.after(30))
        state = graph.get_state(config).values
        assert state["assessment"]["verdict"] == "wrong_source"
        assert state["attempted_tools"] == ["search_documents"]
        assert state["reselections"] == 1
        assert rag.drive_graph(graph, thread, "ignored", []).status == "answered"
    assert lexical.call_count == reads
    team.assert_called_once()

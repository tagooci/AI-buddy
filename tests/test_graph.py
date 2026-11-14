from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import agent.graph as rag
from agent.config import AgentConfig
from agent.schemas import AgentError, AgentSource, Deadline, PreparedQuery, SearchCandidate
from agent.service import Agent


@pytest.fixture
def pipeline(monkeypatch, semantic_model):
    config = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    calls = []
    candidate = SearchCandidate(
        id=uuid4(),
        document_id=uuid4(),
        title="Guide",
        document_path="guide.md",
        section="Setup",
        content="Instructions",
        url="https://example.com/guide",
        version="1",
    )
    source = AgentSource(
        title="Guide",
        document_path="guide.md",
        section="Setup",
        url="https://example.com/guide",
        version="1",
        quote="Instructions",
    )

    def prepare(*args, **kwargs):
        calls.append("prepare")
        return PreparedQuery(query="standalone")

    monkeypatch.setattr(rag, "prepare", prepare)
    monkeypatch.setattr("agent.search.retrieval.ensure_index", lambda *a: None)
    monkeypatch.setattr("agent.search.retrieval.lexical_search", lambda *a: [candidate])
    monkeypatch.setattr("agent.search.retrieval.semantic_search", lambda *a: [candidate])
    monkeypatch.setattr(rag, "rerank", lambda q, candidates, *a: candidates)
    monkeypatch.setattr(rag, "build_context", lambda *a: ([{"id": "S1"}], {"S1": source}))

    def chat(*args, **kwargs):
        calls.append("generate")
        return {"content": '{"content":"Answer", "status":"answered", "source_ids":["S1"]}'}

    agent = Agent(
        config,
        connect=lambda: None,
        llm=SimpleNamespace(chat=chat),
        embeddings=SimpleNamespace(embed=lambda queries, _: [[1.0, 0.0]] * len(queries)),
    )
    semantic_model(agent, "search_documents")
    return agent, calls


def test_pause_resume_does_not_repeat_completed_steps(pipeline):
    agent, calls = pipeline
    saver = InMemorySaver()
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    # Pause after prepare and retrieval; rebuild graph as a new worker would.
    assert (
        rag.drive_graph(
            graph,
            "run",
            "question",
            [],
            lambda: graph.get_state({"configurable": {"thread_id": "run"}}).next == ("rerank",),
        )
        is None
    )
    assert graph.get_state({"configurable": {"thread_id": "run"}}).next == ("rerank",)
    resumed = rag.build_graph(agent, saver, Deadline.after(30))
    answer = rag.drive_graph(resumed, "run", "ignored new input", [])
    assert answer.content == "Answer"
    assert calls == ["prepare", "generate"]
    assert rag.drive_graph(resumed, "run", "ignored", []).content == "Answer"
    assert calls == ["prepare", "generate"]


def test_independent_threads(pipeline):
    agent, calls = pipeline
    graph = rag.build_graph(agent, InMemorySaver(), Deadline.after(30))
    assert rag.drive_graph(graph, "old", "old question", [], lambda: True) is None
    assert rag.drive_graph(graph, "new", "new question", []).status == "answered"
    assert rag.drive_graph(graph, "old", "old question", []).status == "answered"
    assert calls == ["prepare", "generate", "prepare", "generate"]


def test_clarification_skips_retrieval(pipeline, monkeypatch):
    agent, calls = pipeline
    monkeypatch.setattr(
        rag,
        "prepare",
        lambda *a, **kw: PreparedQuery(
            query="?", needs_clarification=True, clarification="Which system?"
        ),
    )
    assert agent.answer("question", []).status == "needs_clarification"
    assert calls == []


def test_empty_context(pipeline, monkeypatch):
    agent, calls = pipeline
    monkeypatch.setattr(rag, "build_context", lambda *a: ([], {}))
    assert agent.answer("question", []).status == "insufficient_context"
    assert calls == ["prepare"]


def test_untrusted_source_rejected(pipeline):
    agent, _ = pipeline
    agent.llm.chat = lambda *a, **kw: {
        "content": '{"content":"Answer", "status":"answered", "source_ids":["invented"]}'
    }
    with pytest.raises(AgentError, match="источниками"):
        agent.answer("question", [])


def test_stop_after_generation_keeps_model_result(pipeline):
    agent, calls = pipeline
    saver = InMemorySaver()
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    assert (
        rag.drive_graph(
            graph,
            "generated",
            "question",
            [],
            lambda: (
                graph.get_state({"configurable": {"thread_id": "generated"}}).next == ("validate",)
            ),
        )
        is None
    )
    assert calls == ["prepare", "generate"]
    graph = rag.build_graph(agent, saver, Deadline.after(30))
    assert rag.drive_graph(graph, "generated", "question", []).content == "Answer"
    assert calls == ["prepare", "generate"]

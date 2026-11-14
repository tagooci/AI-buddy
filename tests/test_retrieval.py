from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent.schemas import AgentError, Deadline, SearchCandidate
from agent.search import retrieval


def test_lexical_survives_embedding_outage(monkeypatch):
    candidate = SearchCandidate(
        id=uuid4(), document_id=uuid4(), title="Guide", document_path="guide.md",
        section="Setup", content="Run tests", url="https://example.org/guide", version="1",
    )
    barrier = Barrier(2)
    def lexical(*args):
        barrier.wait(timeout=2)
        return [candidate]
    def embed(*args):
        barrier.wait(timeout=2)
        raise AgentError("SEARCH_UNAVAILABLE", "offline")
    monkeypatch.setattr(retrieval, "lexical_search", lexical)
    monkeypatch.setattr(retrieval, "ensure_index", lambda *a: None)
    config = SimpleNamespace(max_search_queries=2, rrf_k=60, rerank_limit=10)
    result = retrieval.retrieve(
        ["tests", "tests"], None, SimpleNamespace(embed=embed), config, Deadline.after(5)
    )
    assert [c.id for c in result] == [candidate.id]
    assert result[0].url == candidate.url


def test_outage_without_evidence_is_not_empty_success(monkeypatch):
    monkeypatch.setattr(retrieval, "lexical_search", lambda *a: [])
    def unavailable(*args):
        raise AgentError("SEARCH_NOT_READY", "missing index")
    monkeypatch.setattr(retrieval, "ensure_index", unavailable)
    config = SimpleNamespace(max_search_queries=2, rrf_k=60, rerank_limit=10)
    with pytest.raises(AgentError, match="missing index"):
        retrieval.retrieve(["setup"], None, None, config, Deadline.after(5))


def test_hung_semantic_branch_preserves_fast_lexical_evidence(monkeypatch):
    from threading import Event
    from time import monotonic

    candidate = SearchCandidate(
        id=uuid4(), document_id=uuid4(), title="Guide", document_path="guide.md",
        section="Setup", content="Run tests", url="https://example.org/guide", version="1",
    )
    release = Event()
    monkeypatch.setattr(retrieval, "lexical_search", lambda *a: [candidate])
    monkeypatch.setattr(retrieval, "ensure_index", lambda *a: None)
    def slow_embeddings(*args):
        release.wait(2)
        return [[1., 0.]]
    monkeypatch.setattr(retrieval, "semantic_search", lambda *a: [])
    config = SimpleNamespace(max_search_queries=2, rrf_k=60, rerank_limit=10)
    started = monotonic()
    try:
        result = retrieval.retrieve(
            ["tests"], None, SimpleNamespace(embed=slow_embeddings), config, Deadline.after(.2)
        )
        assert monotonic() - started < .5
        assert [c.id for c in result] == [candidate.id]
    finally:
        release.set()

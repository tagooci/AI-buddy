import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent.schemas import AgentError, Deadline, SearchCandidate
from agent.search import rerank


@pytest.fixture
def candidates():
    doc = uuid4()
    return [
        SearchCandidate(
            id=uuid4(),
            document_id=doc,
            title="Synthetic",
            document_path="guide.md",
            section="Test",
            content=content,
            url="https://example.test/guide",
            version="1",
            score=score,
        )
        for content, score in (("first", 0.8), ("second", 0.6), ("third", 0.4))
    ]


@pytest.fixture
def local_model(monkeypatch):
    class OutOfMemoryError(Exception):
        pass

    fake_torch = SimpleNamespace(
        OutOfMemoryError=OutOfMemoryError, nn=SimpleNamespace(Sigmoid=object)
    )
    model = Mock()
    model.device.type = "cpu"
    loader = Mock(return_value=model)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=loader))
    rerank._load_model.cache_clear()
    yield model, OutOfMemoryError
    rerank._load_model.cache_clear()


def test_rerank_preserves_candidate_scores_when_it_reduces_batch(config, candidates, local_model):
    model, oom = local_model
    model.predict.side_effect = [oom(), [0.2], [0.9], [0.1]]
    ranked = rerank.rerank(
        "test",
        candidates,
        replace(config, rerank_enabled=True, rerank_batch_size=2, min_rerank_score=0.15),
        Deadline.after(5),
    )
    assert [item.id for item in ranked] == [candidates[1].id, candidates[0].id]
    assert [item.rerank_score for item in ranked] == [0.9, 0.2]


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ([0.1], "INVALID_AGENT_RESPONSE"),
        ([0.1, float("nan"), 0.2], "INVALID_AGENT_RESPONSE"),
        (RuntimeError("synthetic provider"), "MODEL_UNAVAILABLE"),
    ],
)
def test_rerank_rejects_invalid_or_failed_inference(config, candidates, local_model, result, code):
    model, _ = local_model
    if isinstance(result, Exception):
        model.predict.side_effect = result
    else:
        model.predict.return_value = result
    with pytest.raises(AgentError) as failure:
        rerank.rerank("test", candidates, replace(config, rerank_enabled=True), Deadline.after(5))
    assert failure.value.code == code

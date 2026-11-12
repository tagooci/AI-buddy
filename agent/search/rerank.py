"""LLM-based reranker, replaceable independently of the search pipeline."""

from dataclasses import replace

from agent.clients.llm import LLMClient
from agent.config import AgentConfig
from agent.prompts import RERANK_PROMPT
from agent.schemas import AgentError, Deadline, RerankResult, SearchCandidate


def rerank(
    question: str,
    candidates: list[SearchCandidate],
    llm: LLMClient,
    config: AgentConfig,
    deadline: Deadline,
) -> list[SearchCandidate]:
    if not candidates or not config.rerank_enabled:
        return candidates[: config.context_chunks]
    scored: list[SearchCandidate] = []
    # Bound prompt/output size instead of sending the entire corpus to a model.
    for offset in range(0, len(candidates), 10):
        batch = candidates[offset : offset + 10]
        result = llm.structured(
            RERANK_PROMPT,
            {
                "question": question,
                "candidates": [
                    {"id": str(c.id), "title": c.title, "section": c.section, "content": c.content}
                    for c in batch
                ],
            },
            RerankResult,
            deadline,
            model=config.rerank_model or config.llm_model,
        )
        scores = {item.id: item.score for item in result.items}
        expected = {str(c.id) for c in batch}
        if len(scores) != len(result.items) or set(scores) != expected:
            raise AgentError("INVALID_AGENT_RESPONSE", "Реранкер вернул неверные ID кандидатов.")
        scored.extend(replace(c, rerank_score=scores[str(c.id)]) for c in batch)
    scored.sort(key=lambda c: (-(c.rerank_score or 0), -c.score, str(c.id)))
    return [c for c in scored if (c.rerank_score or 0) >= config.min_rerank_score][
        : config.context_chunks
    ]

"""Reciprocal Rank Fusion: merge ranks, not incompatible raw search scores."""

from dataclasses import replace
from uuid import UUID

from agent.schemas import SearchCandidate


def fuse(
    rankings: list[list[SearchCandidate]],
    *,
    k: int = 60,
    limit: int = 30,
) -> list[SearchCandidate]:
    if k <= 0 or limit <= 0:
        raise ValueError("RRF k and limit must be positive.")
    scores: dict[UUID, float] = {}
    items: dict[UUID, SearchCandidate] = {}
    for ranking in rankings:
        seen: set[UUID] = set()
        for rank, item in enumerate(ranking, 1):
            if item.id in seen:
                continue
            seen.add(item.id)
            items[item.id] = item
            scores[item.id] = scores.get(item.id, 0.0) + 1 / (k + rank)
    ordered = sorted(items, key=lambda uid: (-scores[uid], str(uid)))
    return [replace(items[uid], score=scores[uid]) for uid in ordered[:limit]]

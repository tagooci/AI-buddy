"""Internal search types. Public answer types come from contracts.agent."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from contracts.agent import AgentAnswer, AgentSource, HistoryMessage

__all__ = [
    "AgentAnswer",
    "AgentSource",
    "HistoryMessage",
    "AgentError",
    "Deadline",
    "SearchCandidate",
    "SourceDocument",
    "ParsedChunk",
    "PreparedQuery",
    "GenerationResult",
    "ConnectionFactory",
]

ConnectionFactory = Callable[[], Any]


class AgentError(RuntimeError):
    """Transport-independent error; Flask must map code to its HTTP contract."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class Deadline:
    expires_at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(monotonic() + seconds)

    def remaining(self, maximum: float | None = None) -> float:
        remaining = self.expires_at - monotonic()
        if remaining <= 0:
            raise AgentError("AGENT_TIMEOUT", "Истекло время обработки вопроса.", retryable=True)
        return min(remaining, maximum) if maximum is not None else remaining


@dataclass(frozen=True)
class SourceDocument:
    path: str
    title: str
    url: str
    content: str
    version: str


@dataclass(frozen=True)
class ParsedChunk:
    id: UUID
    document_id: UUID
    section: str
    content: str
    parent_section_id: UUID | None
    searchable: bool = True


@dataclass(frozen=True)
class SearchCandidate:
    id: UUID
    document_id: UUID
    title: str
    document_path: str
    section: str
    content: str
    url: str
    version: str
    parent_section_id: UUID | None = None
    score: float = 0.0
    rerank_score: float | None = None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PreparedQuery(StrictModel):
    query: str = Field(min_length=1, max_length=2000)
    needs_clarification: bool = False
    clarification: str = Field(default="", max_length=1000)


class GenerationResult(StrictModel):
    content: str = Field(min_length=1, max_length=20000)
    status: Literal["answered", "needs_clarification", "insufficient_context"]
    source_ids: list[str] = Field(default_factory=list, max_length=20)


class RerankItem(StrictModel):
    id: str
    score: float = Field(ge=0, le=1, allow_inf_nan=False)


class RerankResult(StrictModel):
    items: list[RerankItem]


def validate_vector(values: object, dimensions: int) -> list[float]:
    if not isinstance(values, list) or len(values) != dimensions:
        raise ValueError(f"Expected an embedding with {dimensions} dimensions.")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        raise ValueError("Embedding must contain numbers.")
    result = [float(v) for v in values]
    if not all(isfinite(v) for v in result) or not any(v != 0 for v in result):
        raise ValueError("Embedding must be finite and nonzero.")
    return result

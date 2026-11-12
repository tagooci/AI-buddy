"""Embedding endpoint with batching and dimension/order validation."""

from __future__ import annotations

from agent.clients.llm import post_json
from agent.config import AgentConfig
from agent.schemas import AgentError, Deadline, validate_vector


class EmbeddingClient:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config

    def embed(self, texts: list[str], deadline: Deadline) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        size = self.config.embedding_batch_size
        for offset in range(0, len(texts), size):
            batch = texts[offset : offset + size]
            raw = post_json(
                self.config.embedding_base_url + "/embeddings",
                {"model": self.config.embedding_model, "input": batch, "encoding_format": "float"},
                self.config.embedding_api_key,
                deadline,
                self.config.request_timeout,
                error_code="SEARCH_UNAVAILABLE",
            )
            try:
                rows = raw["data"]
                if not isinstance(rows, list) or len(rows) != len(batch):
                    raise ValueError("Wrong embedding count")
                indexes = [row["index"] for row in rows]
                if any(type(i) is not int for i in indexes) or set(indexes) != set(
                    range(len(batch))
                ):
                    raise ValueError("Wrong embedding indexes")
                vectors.extend(
                    validate_vector(row["embedding"], self.config.embedding_dimensions)
                    for row in sorted(rows, key=lambda row: row["index"])
                )
            except (KeyError, TypeError, ValueError) as error:
                raise AgentError(
                    "SEARCH_UNAVAILABLE",
                    "Embedding-сервис вернул неверные векторы.",
                ) from error
        return vectors


def vector_literal(vector: list[float]) -> str:
    """Pass the result as a SQL parameter cast to vector, never interpolate into SQL."""
    return "[" + ",".join(str(value) for value in vector) + "]"

"""Cosine-distance retrieval and index readiness checks."""

from __future__ import annotations

from psycopg.rows import dict_row

from agent.clients.embeddings import vector_literal
from agent.config import AgentConfig
from agent.schemas import AgentError, ConnectionFactory, Deadline, SearchCandidate, validate_vector
from agent.search.lexical import FIELDS, candidate, search_connection


def ensure_index(
    connect: ConnectionFactory,
    config: AgentConfig,
    deadline: Deadline,
) -> None:
    with search_connection(connect, deadline) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT count(*) AS count,
                    min(vector_dims(c.embedding)) AS min_dim,
                    max(vector_dims(c.embedding)) AS max_dim
                FROM chunks c JOIN documents d ON d.id = c.document_id
                WHERE c.embedding IS NOT NULL AND starts_with(d.url, %s)
                """,
                (config.source_url_prefix,),
            )
            row = cur.fetchone()
    if not row or row["count"] == 0:
        raise AgentError("SEARCH_NOT_READY", "Playbook ещё не проиндексирован.", retryable=True)
    if (
        row["min_dim"] != config.embedding_dimensions
        or row["max_dim"] != config.embedding_dimensions
    ):
        raise AgentError(
            "SEARCH_NOT_READY",
            "Размерность индекса не совпадает с моделью. Переиндексируйте Playbook.",
        )


def search(
    vector: list[float],
    connect: ConnectionFactory,
    config: AgentConfig,
    deadline: Deadline,
) -> list[SearchCandidate]:
    value = vector_literal(validate_vector(vector, config.embedding_dimensions))
    with search_connection(connect, deadline) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT {FIELDS}, 1 - (c.embedding <=> %s::vector) AS score
                FROM chunks c JOIN documents d ON d.id = c.document_id
                WHERE c.embedding IS NOT NULL AND starts_with(d.url, %s)
                  AND vector_dims(c.embedding) = %s
                ORDER BY c.embedding <=> %s::vector, c.id LIMIT %s
                """,
                (
                    value,
                    config.source_url_prefix,
                    config.embedding_dimensions,
                    value,
                    config.candidates_per_search,
                ),
            )
            return [candidate(row) for row in cur.fetchall()]

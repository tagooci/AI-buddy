"""PostgreSQL full-text search (not BM25). No imports from Flask models."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from agent.config import AgentConfig
from agent.schemas import AgentError, ConnectionFactory, Deadline, SearchCandidate

FIELDS = """
    c.id, c.document_id, c.parent_section_id, c.section, c.content,
    d.title, d.path AS document_path, d.url, d.version
"""


@contextmanager
def search_connection(connect: ConnectionFactory, deadline: Deadline):
    """Own the connection and transaction; never reuse Flask's scoped session."""
    try:
        with connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(max(1, int(deadline.remaining(10) * 1000))),),
                )
            yield conn
        deadline.remaining()
    except psycopg.errors.QueryCanceled as error:
        raise AgentError("AGENT_TIMEOUT", "Истекло время поиска в БД.", retryable=True) from error
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedFunction) as error:
        raise AgentError(
            "SEARCH_NOT_READY",
            "Поисковая схема не готова. Примените миграции и pgvector.",
            retryable=True,
        ) from error
    except (psycopg.OperationalError, psycopg.InterfaceError) as error:
        raise AgentError("DATABASE_UNAVAILABLE", "БД недоступна.", retryable=True) from error
    except psycopg.Error as error:
        raise AgentError("SEARCH_UNAVAILABLE", "Не удалось выполнить поиск в БД.") from error


def candidate(row: dict[str, Any]) -> SearchCandidate:
    return SearchCandidate(
        id=row["id"],
        document_id=row["document_id"],
        title=row["title"],
        document_path=row["document_path"],
        section=row["section"],
        content=row["content"],
        url=row["url"],
        version=row["version"],
        parent_section_id=row["parent_section_id"],
        score=float(row.get("score", 0.0)),
    )


def search(
    query: str,
    connect: ConnectionFactory,
    config: AgentConfig,
    deadline: Deadline,
) -> list[SearchCandidate]:
    if not query.strip():
        return []
    with search_connection(connect, deadline) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                WITH q AS (SELECT websearch_to_tsquery(%s::regconfig, %s) AS value)
                SELECT {FIELDS}, ts_rank_cd(c.search_vector, q.value) AS score
                FROM chunks c JOIN documents d ON d.id = c.document_id CROSS JOIN q
                WHERE c.embedding IS NOT NULL AND c.search_vector @@ q.value
                  AND starts_with(d.url, %s)
                ORDER BY score DESC, c.id LIMIT %s
                """,
                (
                    config.text_search_config,
                    query,
                    config.source_url_prefix,
                    config.candidates_per_search,
                ),
            )
            return [candidate(row) for row in cur.fetchall()]

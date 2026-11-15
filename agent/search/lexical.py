"""PostgreSQL full-text search using shared SQLAlchemy models."""

from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Text, func, select
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from agent.config import AgentConfig
from agent.schemas import AgentError, ConnectionFactory, Deadline, SearchCandidate
from app.models import Chunk, Document

FIELDS = (
    Chunk.id,
    Chunk.document_id,
    Chunk.parent_section_id,
    Chunk.section,
    Chunk.content,
    Document.title,
    Document.path.label("document_path"),
    Document.url,
    Document.version,
)


@contextmanager
def search_connection(connect: ConnectionFactory, deadline: Deadline):
    """Own the transaction; never reuse Flask's scoped session."""
    try:
        with connect() as conn:
            conn.execute(
                select(
                    func.set_config(
                        "statement_timeout",
                        str(max(1, int(deadline.remaining(10) * 1000))),
                        True,
                    )
                )
            )
            yield conn
        deadline.remaining()
    except DBAPIError as error:
        code = getattr(error.orig, "sqlstate", None)
        if code == "57014":
            raise AgentError(
                "AGENT_TIMEOUT", "Истекло время поиска в БД.", retryable=True
            ) from error
        if code in {"42P01", "42883"}:
            raise AgentError(
                "SEARCH_NOT_READY",
                "Поисковая схема не готова. Примените миграции и pgvector.",
                retryable=True,
            ) from error
        if isinstance(error, (OperationalError, InterfaceError)):
            raise AgentError("DATABASE_UNAVAILABLE", "БД недоступна.", retryable=True) from error
        raise AgentError("SEARCH_UNAVAILABLE", "Не удалось выполнить поиск в БД.") from error


def candidate(row: Any) -> SearchCandidate:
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
    tsquery = func.websearch_to_tsquery(config.text_search_config, query)
    score = func.ts_rank_cd(Chunk.search_vector, tsquery).label("score")
    statement = (
        select(*FIELDS, score)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.search_vector.is_not(None),
            Chunk.search_vector.bool_op("@@")(tsquery),
            func.starts_with(Document.url, config.source_url_prefix),
        )
        .order_by(score.desc(), Chunk.id)
        .limit(config.candidates_per_search)
    )
    with search_connection(connect, deadline) as conn:
        rows = [candidate(row) for row in conn.execute(statement).mappings()]
        if rows or '"' in query or re.search(r"(?:^|\s)-\S", query):
            # Quoted phrases and exclusions express explicit constraints; never relax them.
            return rows
        # Natural-language queries often contain extra concepts absent from any one chunk.
        # Relax conjunctions only after the precise query failed; lexemes stay PostgreSQL-owned.
        broad_query = func.to_tsquery(
            config.text_search_config,
            func.replace(func.plainto_tsquery(config.text_search_config, query).cast(Text),
                         " & ", " | "),
        )
        broad_score = func.ts_rank_cd(Chunk.search_vector, broad_query).label("score")
        fallback = (
            select(*FIELDS, broad_score)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.search_vector.bool_op("@@")(broad_query),
                   func.starts_with(Document.url, config.source_url_prefix))
            .order_by(broad_score.desc(), Chunk.id)
            .limit(config.candidates_per_search)
        )
        return [candidate(row) for row in conn.execute(fallback).mappings()]

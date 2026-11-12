"""Cosine-distance retrieval and index readiness through SQLAlchemy/pgvector."""

from sqlalchemy import func, select

from agent.config import AgentConfig
from agent.schemas import AgentError, ConnectionFactory, Deadline, SearchCandidate, validate_vector
from agent.search.lexical import FIELDS, candidate, search_connection
from app.models import Chunk, Document


def ensure_index(connect: ConnectionFactory, config: AgentConfig, deadline: Deadline) -> None:
    statement = (
        select(
            func.count().label("count"),
            func.min(func.vector_dims(Chunk.embedding)).label("min_dim"),
            func.max(func.vector_dims(Chunk.embedding)).label("max_dim"),
        )
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.embedding.is_not(None), func.starts_with(Document.url, config.source_url_prefix)
        )
    )
    with search_connection(connect, deadline) as conn:
        row = conn.execute(statement).mappings().one()
    if row["count"] == 0:
        raise AgentError("SEARCH_NOT_READY", "В БД ещё нет поисковых данных.", retryable=True)
    if (
        row["min_dim"] != config.embedding_dimensions
        or row["max_dim"] != config.embedding_dimensions
    ):
        raise AgentError(
            "SEARCH_NOT_READY",
            "Размерность индекса не совпадает с моделью. Требуется отдельная миграция индекса.",
        )


def search(
    vector: list[float],
    connect: ConnectionFactory,
    config: AgentConfig,
    deadline: Deadline,
) -> list[SearchCandidate]:
    value = validate_vector(vector, config.embedding_dimensions)
    distance = Chunk.embedding.cosine_distance(value)
    statement = (
        select(*FIELDS, (1 - distance).label("score"))
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.embedding.is_not(None),
            func.starts_with(Document.url, config.source_url_prefix),
            func.vector_dims(Chunk.embedding) == config.embedding_dimensions,
        )
        .order_by(distance, Chunk.id)
        .limit(config.candidates_per_search)
    )
    with search_connection(connect, deadline) as conn:
        return [candidate(row) for row in conn.execute(statement).mappings()]

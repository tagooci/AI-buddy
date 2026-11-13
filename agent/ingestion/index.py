"""Insert only previously unseen local files; never update or delete existing documents."""

from __future__ import annotations

import argparse
import logging
from collections import defaultdict

from sqlalchemy import delete, func, insert, literal_column, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from agent.clients.embeddings import EmbeddingClient
from agent.config import AgentConfig, connection_factory
from agent.ingestion.load import DEFAULT_DATA_DIR, load_local
from agent.ingestion.parse import document_id, parse
from agent.schemas import AgentError, ConnectionFactory, Deadline, SourceDocument
from app.models import Chunk, Document

logger = logging.getLogger(__name__)


def _database_error(error: DBAPIError) -> AgentError:
    original = error.orig
    sqlstate = getattr(original, "sqlstate", None)
    logger.error(
        "Index access failed: sqlstate=%s error_type=%s", sqlstate, type(original).__name__
    )
    if sqlstate == "57014":
        return AgentError("AGENT_TIMEOUT", "Истекло время индексации в БД.", retryable=True)
    if isinstance(error, (OperationalError, InterfaceError)):
        return AgentError("DATABASE_UNAVAILABLE", "БД недоступна.", retryable=True)
    return AgentError(
        "SEARCH_UNAVAILABLE",
        "Ошибка индексации. Транзакция отменена. "
        f"PostgreSQL: {type(original).__name__}, SQLSTATE {sqlstate or 'unknown'}.",
    )


def index_documents(
    documents: list[SourceDocument],
    config: AgentConfig,
    *,
    connect: ConnectionFactory | None = None,
    embeddings: EmbeddingClient | None = None,
) -> dict[str, int]:
    """Existing paths are skipped BEFORE parsing and embeddings.

    Embeddings happen outside the write transaction. ON CONFLICT DO NOTHING also
    prevents a concurrent insertion from replacing an existing document.
    """
    result = {"documents": 0, "skipped_documents": 0, "chunks": 0, "searchable_chunks": 0}
    if not documents:
        return result
    if len({d.path for d in documents}) != len(documents):
        raise AgentError("INVALID_REQUEST", "Пути загружаемых файлов должны быть уникальными.")
    connect = connect or connection_factory(config)
    deadline = Deadline.after(config.ingestion_timeout)
    try:
        # Close this read transaction before parsing/embedding calls.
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
            existing = dict(
                conn.execute(
                    select(Document.path, Document.version).where(
                        Document.path.in_([d.path for d in documents])
                    )
                ).all()
            )
    except DBAPIError as error:
        raise _database_error(error) from error
    pending = [
        document for document in documents if existing.get(document.path) != document.version
    ]
    result["skipped_documents"] = len(documents) - len(pending)
    if not pending:
        return result
    by_id = {document_id(document): document for document in pending}
    chunks = [chunk for document in pending for chunk in parse(document, config.chunk_max_chars)]
    if len({chunk.id for chunk in chunks}) != len(chunks):
        raise AgentError("SEARCH_UNAVAILABLE", "Парсер сформировал повторяющиеся ID фрагментов.")
    groups = defaultdict(list)
    seen = set()
    for chunk in chunks:
        if chunk.parent_section_id is not None and chunk.parent_section_id not in seen:
            raise AgentError("SEARCH_UNAVAILABLE", "Некорректная связь родительских фрагментов.")
        seen.add(chunk.id)
        groups[chunk.document_id].append(chunk)
    if any(not any(chunk.searchable for chunk in groups[uid]) for uid in by_id):
        raise AgentError("INVALID_REQUEST", "В одном из новых файлов нет текста для поиска.")
    searchable = [chunk for chunk in chunks if chunk.searchable]
    texts = [f"{by_id[c.document_id].title}\n{c.section}\n{c.content}" for c in searchable]
    embeddings = embeddings or EmbeddingClient(config)
    vectors = embeddings.embed(texts, deadline)
    if len(vectors) != len(searchable):
        raise AgentError("SEARCH_UNAVAILABLE", "Неполный набор embeddings.")
    vector_by_id = {chunk.id: vector for chunk, vector in zip(searchable, vectors, strict=True)}
    try:
        with connect() as conn:
            conn.execute(
                select(
                    func.set_config(
                        "statement_timeout",
                        str(max(1, int(deadline.remaining(30) * 1000))),
                        True,
                    )
                )
            )
            for uid, document in sorted(by_id.items(), key=lambda item: str(item[0])):
                deadline.remaining()
                conn.execute(
                    select(
                        func.pg_advisory_xact_lock(
                            int.from_bytes(uid.bytes[:8], "big", signed=True)
                        )
                    )
                )
                current = conn.execute(
                    select(Document.id, Document.version).where(Document.path == document.path)
                ).first()
                if current and current.version == document.version:
                    result["skipped_documents"] += 1
                    continue
                if current:
                    # Embeddings were computed against this version snapshot. Never overwrite a newer concurrent update.
                    if current.version != existing.get(document.path):
                        raise AgentError(
                            "INDEX_CONFLICT",
                            "Документ изменён параллельной индексацией. Повторите запуск.",
                            retryable=True,
                        )
                    uid = current.id
                    conn.execute(delete(Chunk).where(Chunk.document_id == uid))
                    conn.execute(delete(Document).where(Document.id == uid))
                statement = (
                    pg_insert(Document)
                    .values(
                        id=uid,
                        path=document.path,
                        title=document.title,
                        url=document.url,
                        content=document.content,
                        version=document.version,
                    )
                    .on_conflict_do_nothing(index_elements=[Document.path])
                    .returning(Document.id)
                )
                if conn.execute(statement).scalar_one_or_none() is None:
                    result["skipped_documents"] += 1
                    continue
                for chunk in groups[uid]:
                    deadline.remaining()
                    search_vector = None
                    if chunk.searchable:
                        title_vector = func.setweight(
                            func.to_tsvector(
                                config.text_search_config,
                                document.title + " " + chunk.section,
                            ),
                            literal_column("'A'"),
                        )
                        body_vector = func.setweight(
                            func.to_tsvector(
                                config.text_search_config,
                                chunk.content,
                            ),
                            literal_column("'B'"),
                        )
                        search_vector = title_vector.op("||")(body_vector)
                    conn.execute(
                        insert(Chunk).values(
                            id=chunk.id,
                            document_id=uid,
                            section=chunk.section,
                            parent_section_id=chunk.parent_section_id,
                            content=chunk.content,
                            embedding=vector_by_id.get(chunk.id),
                            search_vector=search_vector,
                        )
                    )
                    result["chunks"] += 1
                    result["searchable_chunks"] += int(chunk.searchable)
                result["documents"] += 1
            deadline.remaining()
    except DBAPIError as error:
        raise _database_error(error) from error
    logger.info("Data indexed: %s", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Index only new files from a local data folder")
    parser.add_argument("--data", default=str(DEFAULT_DATA_DIR), help="Folder with .md/.txt files")
    parser.add_argument("--source-base-url", help="Actual web URL serving the same file paths")
    args = parser.parse_args()
    from dotenv import load_dotenv

    load_dotenv()
    try:
        config = AgentConfig.from_env()
        documents = load_local(
            args.data,
            source_base_url=args.source_base_url,
            deadline=Deadline.after(config.ingestion_timeout),
        )
        result = index_documents(documents, config)
    except AgentError as error:
        parser.exit(1, f"{error.code}: {error.message}\n")
    print(result)


if __name__ == "__main__":
    main()

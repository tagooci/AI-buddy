"""Explicit CLI/function for indexing. Importing the agent never loads a corpus."""

from __future__ import annotations

import argparse
import logging
import os

import psycopg

from agent.clients.embeddings import EmbeddingClient, vector_literal
from agent.config import AgentConfig, connection_factory
from agent.ingestion.load import load_github, load_local
from agent.ingestion.parse import document_id, parse
from agent.schemas import AgentError, ConnectionFactory, Deadline, SourceDocument

logger = logging.getLogger(__name__)


def index_documents(
    documents: list[SourceDocument],
    config: AgentConfig,
    *,
    connect: ConnectionFactory | None = None,
    embeddings: EmbeddingClient | None = None,
) -> dict[str, int]:
    """Rebuild the configured Playbook corpus atomically, preserving all message history.

    Full re-embedding is deliberate: the current schema has no embedding-model metadata.
    Never skip documents solely because their Git commit is unchanged.
    """
    if not documents or len({d.path for d in documents}) != len(documents):
        raise ValueError("Provide a nonempty corpus with unique document paths.")
    if len({d.version for d in documents}) != 1:
        raise ValueError("All documents must belong to the same revision.")
    if any(not d.url.startswith(config.source_url_prefix) for d in documents):
        raise ValueError("Document URL is outside the configured Playbook repository.")
    connect = connect or connection_factory(config)
    embeddings = embeddings or EmbeddingClient(config)
    deadline = Deadline.after(config.ingestion_timeout)
    by_id = {document_id(d): d for d in documents}
    chunks = [chunk for document in documents for chunk in parse(document, config.chunk_max_chars)]
    searchable = [c for c in chunks if c.searchable]
    if not searchable:
        raise ValueError("No searchable content; refusing to replace the current index.")
    texts = [f"{by_id[c.document_id].title}\n{c.section}\n{c.content}" for c in searchable]
    vectors = embeddings.embed(texts, deadline)
    if len(vectors) != len(searchable):
        raise AgentError("SEARCH_UNAVAILABLE", "Неполный набор embeddings.")
    vector_by_id = {c.id: vector_literal(v) for c, v in zip(searchable, vectors, strict=True)}
    try:
        with connect() as conn:
            with conn.cursor() as cur:
                timeout = str(max(1, int(deadline.remaining(30) * 1000)))
                cur.execute("SELECT set_config('statement_timeout', %s, true)", (timeout,))
                # Serialize competing rebuilds. Readers see old or new data, never half an index.
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (config.playbook_repo,))
                cur.execute(
                    "SELECT id FROM documents WHERE starts_with(url, %s)",
                    (config.source_url_prefix,),
                )
                old_ids = [row["id"] if isinstance(row, dict) else row[0] for row in cur.fetchall()]
                if old_ids:
                    cur.execute("DELETE FROM chunks WHERE document_id = ANY(%s)", (old_ids,))
                stored_ids = {}
                for document in documents:
                    cur.execute(
                        """
                        INSERT INTO documents (id, path, title, url, content, version)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (path) DO UPDATE SET
                            title = EXCLUDED.title, url = EXCLUDED.url,
                            content = EXCLUDED.content, version = EXCLUDED.version
                        WHERE starts_with(documents.url, %s)
                        RETURNING id
                        """,
                        (
                            document_id(document),
                            document.path,
                            document.title,
                            document.url,
                            document.content,
                            document.version,
                            config.source_url_prefix,
                        ),
                    )
                    stored = cur.fetchone()
                    if stored is None:
                        raise ValueError("Document path belongs to another corpus.")
                    stored_ids[document_id(document)] = (
                        stored["id"] if isinstance(stored, dict) else stored[0]
                    )
                # Parents appear before children, satisfying the self-referencing FK.
                for chunk in chunks:
                    deadline.remaining()
                    source = by_id[chunk.document_id]
                    cur.execute(
                        """
                        INSERT INTO chunks
                            (id, document_id, section, parent_section_id, content, embedding,
                             search_vector)
                        VALUES (%s, %s, %s, %s, %s, %s::vector,
                            CASE WHEN %s THEN
                                setweight(to_tsvector(%s::regconfig, %s), 'A') ||
                                setweight(to_tsvector(%s::regconfig, %s), 'B')
                            ELSE NULL END)
                        """,
                        (
                            chunk.id,
                            stored_ids[chunk.document_id],
                            chunk.section,
                            chunk.parent_section_id,
                            chunk.content,
                            vector_by_id.get(chunk.id),
                            chunk.searchable,
                            config.text_search_config,
                            source.title + " " + chunk.section,
                            config.text_search_config,
                            chunk.content,
                        ),
                    )
                # Remove files deleted from the selected Git revision, within this corpus only.
                cur.execute(
                    "DELETE FROM documents WHERE starts_with(url, %s) AND NOT (id = ANY(%s))",
                    (config.source_url_prefix, list(stored_ids.values())),
                )
                deadline.remaining()
    except (psycopg.OperationalError, psycopg.InterfaceError) as error:
        raise AgentError(
            "DATABASE_UNAVAILABLE", "Не удалось записать индекс в БД.", retryable=True
        ) from error
    except psycopg.Error as error:
        raise AgentError(
            "SEARCH_UNAVAILABLE", "Ошибка записи индекса. Транзакция отменена."
        ) from error
    result = {
        "documents": len(documents),
        "chunks": len(chunks),
        "searchable_chunks": len(searchable),
    }
    logger.info("Playbook indexed: %s", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Index a fixed Playbook Git revision")
    parser.add_argument("--local", help="Path to a local Playbook Git checkout")
    parser.add_argument(
        "--revision", help="Git revision; defaults to HEAD locally, master remotely"
    )
    args = parser.parse_args()
    # Loading .env is explicit CLI behaviour, not a module-import side effect.
    from dotenv import load_dotenv

    load_dotenv()
    config = AgentConfig.from_env()
    deadline = Deadline.after(config.ingestion_timeout)
    try:
        if args.local:
            documents = load_local(
                args.local, config.playbook_repo, args.revision or "HEAD", deadline=deadline
            )
        else:
            documents = load_github(
                config.playbook_repo,
                args.revision or "master",
                deadline=deadline,
                token=os.getenv("GITHUB_TOKEN", ""),
            )
        result = index_documents(documents, config)
    except AgentError as error:
        parser.exit(1, f"{error.code}: {error.message}\n")
    print(result)


if __name__ == "__main__":
    main()

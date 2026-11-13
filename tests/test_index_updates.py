import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select

from agent.config import AgentConfig
from agent.ingestion.index import index_documents
from agent.schemas import SourceDocument
from app.models import Chunk, Document


def test_changed_document_replaces_chunks_and_unchanged_skips_embedding():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required")
    engine = create_engine(url)
    cfg = AgentConfig(
        database_url=url,
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    path = f"test-{uuid4()}.md"
    calls = []

    def embed(texts, deadline):
        calls.append(texts)
        return [[1.0, 0.0] for _ in texts]

    embeddings = SimpleNamespace(embed=embed)

    def run(content, version):
        return index_documents(
            [SourceDocument(path, "Guide", "https://example.com/guide", content, version)],
            cfg,
            connect=engine.begin,
            embeddings=embeddings,
        )

    run("# Guide\n\nOld instructions", "old")
    run("# Guide\n\nNew instructions", "new")
    assert run("# Guide\n\nNew instructions", "new")["skipped_documents"] == 1
    assert len(calls) == 2
    with engine.connect() as c:
        rows = (
            c.execute(select(Chunk.content).join(Document).where(Document.path == path))
            .scalars()
            .all()
        )
        assert rows and all("Old instructions" not in item for item in rows)
        assert any("New instructions" in item for item in rows)

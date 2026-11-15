import os
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete

from agent.config import AgentConfig
from agent.ingestion.index import index_documents
from agent.schemas import Deadline, SourceDocument
from agent.search.lexical import search
from app.models import Document


def test_natural_query_finds_guide_with_extra_terms_and_preserves_scope():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required")
    engine = create_engine(url)
    prefix = f"https://example.org/{uuid4()}/"
    cfg = AgentConfig(
        database_url=url, llm_base_url="http://localhost/v1", llm_model="test",
        embedding_base_url="http://localhost/v1", embedding_model="test",
        embedding_dimensions=2, source_url_prefix=prefix, rerank_enabled=False,
    )
    docs = [
        SourceDocument(prefix + "review", "Код-ревью", prefix + "review",
                       "# Код-ревью\n\nПеред отправкой изменений запустите тесты.", "1"),
        SourceDocument(prefix + "holiday", "Отпуск", prefix + "holiday",
                       "# Отпуск\n\nСогласуйте даты отпуска с руководителем.", "1"),
    ]
    try:
        index_documents(docs, cfg, connect=engine.begin,
                        embeddings=SimpleNamespace(embed=lambda texts, _: [[1., 0.]] * len(texts)))
        result = search("Как подготовить код-ревью стажёру перед обсуждением",
                        engine.begin, cfg, Deadline.after(5))
        assert result and result[0].url == prefix + "review"
        assert all(r.url != prefix + "holiday" for r in result)
        assert not search('"несуществующая фраза код-ревью"', engine.begin, cfg, Deadline.after(5))
        assert not search("код-ревью -тесты", engine.begin, cfg, Deadline.after(5))
        assert not search("код-ревью", engine.begin,
                          replace(cfg, source_url_prefix=prefix + "private/"), Deadline.after(5))
    finally:
        with engine.begin() as conn:
            conn.execute(delete(Document).where(Document.path.in_([d.path for d in docs])))
        engine.dispose()

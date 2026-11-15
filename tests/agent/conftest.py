from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete

from agent.config import AgentConfig
from app.models import Document


@pytest.fixture
def config():
    return AgentConfig(
        database_url="postgresql+psycopg:///unused_test",
        llm_base_url="https://model.example.test",
        llm_model="synthetic-chat",
        embedding_base_url="https://model.example.test",
        embedding_model="synthetic-vectors",
        embedding_dimensions=2,
        rerank_enabled=False,
    )


@pytest.fixture
def corpus(database_url, config):
    prefix = uuid4().hex
    config = replace(
        config, database_url=database_url, source_url_prefix=f"https://kb.example.test/{prefix}/"
    )
    engine = create_engine(database_url)
    try:
        yield config, engine, prefix
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(Document).where(Document.url.startswith(config.source_url_prefix))
            )
        engine.dispose()

from collections import deque
from uuid import uuid4

import pytest

from app.app import create_app
from app.extensions import db
from app.services import runs
from contracts.agent import AgentAnswer


@pytest.fixture
def make_app(database_url, monkeypatch):
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.delenv("WEB_DIST", raising=False)
    for key, value in {
        "DATABASE_URL": database_url,
        "TEST_USER_ROLE": "intern",
        "ADAPTATION_START_DATE": "2024-01-31",
        "PROCESSING_TIMEOUT_SECONDS": "120",
        "AGENT_HISTORY_LIMIT": "20",
        "AGENT_PROFILE": "",
        "AGENT_LLM_BASE_URL": "http://127.0.0.1:1",
        "AGENT_LLM_MODEL": "fixture-chat",
        "AGENT_EMBEDDING_MODEL": "fixture-embedding",
        "AGENT_EMBEDDING_DIMENSIONS": "1024",
    }.items():
        monkeypatch.setenv(key, value)

    applications = []

    def make():
        monkeypatch.setenv("TEST_USER_ID", str(uuid4()))
        application = create_app()
        application.config["TESTING"] = True
        applications.append(application)
        return application

    yield make

    for application in applications:
        application.extensions["answer_executor"].shutdown()
        with application.app_context():
            db.engine.dispose()


@pytest.fixture
def application(make_app):
    return make_app()


@pytest.fixture
def client(application):
    return application.test_client()


@pytest.fixture
def agent_reply(monkeypatch):
    def answer(graph, thread, question, history, should_pause):
        if should_pause():
            return None
        return AgentAnswer(
            content="Синтетический ответ", status="answered", basis="tools", sources=[]
        )

    monkeypatch.setattr(runs, "drive_graph", answer)


@pytest.fixture
def jobs(application, monkeypatch, agent_reply):
    queue = deque()

    def submit(callback):
        queue.append(callback)
        return True

    monkeypatch.setattr(application.extensions["answer_executor"], "submit", submit)
    return queue

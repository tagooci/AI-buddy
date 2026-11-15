"""Integration tests against a disposable, migrated PostgreSQL database.

TEST_DATABASE_URL must point to a test database. Never use the application database.
"""

import os
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres import PostgresSaver

import agent.graph as rag
from agent.config import AgentConfig
from agent.schemas import PreparedQuery
from agent.service import Agent
from app.app import create_app


@pytest.fixture
def app(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.setenv("TEST_USER_ID", str(uuid4()))
    application = create_app()
    application.config["TESTING"] = True
    yield application
    application.extensions["answer_executor"]._pool.shutdown(wait=True)


def wait_status(client, message_id, status):
    until = monotonic() + 8
    while monotonic() < until:
        response = client.get(f"/api/messages/{message_id}")
        assert response.status_code == 200
        if response.json["user_message"]["status"] == status:
            return response.json
        sleep(0.02)
    pytest.fail(f"Expected {status}: {response.json}")


def test_stop_new_question_resume_from_postgres(app, monkeypatch, semantic_model):
    import app.services.runs as runs

    cfg = AgentConfig(
        database_url=os.environ["TEST_DATABASE_URL"],
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    entered, release = Event(), Event()
    calls = []

    def prepare(question, *args, **kwargs):
        calls.append(question)
        if question == "old":
            entered.set()
            assert release.wait(5)
        return PreparedQuery(query=question)

    monkeypatch.setattr(rag, "prepare", prepare)
    monkeypatch.setattr("agent.search.retrieval.ensure_index", lambda *a: None)
    monkeypatch.setattr("agent.search.retrieval.lexical_search", lambda *a: [])
    monkeypatch.setattr("agent.search.retrieval.semantic_search", lambda *a: [])
    monkeypatch.setattr(rag, "rerank", lambda *a: [])
    monkeypatch.setattr(rag, "build_context", lambda *a: ([], {}))
    fake = Agent(
        cfg,
        connect=lambda: None,
        llm=SimpleNamespace(),
        embeddings=SimpleNamespace(embed=lambda qs, _: [[1.0, 0.0]] * len(qs)),
    )
    semantic_model(fake, "search_documents")
    monkeypatch.setattr(runs, "Agent", lambda *a, **kw: fake)
    monkeypatch.setattr(runs.AgentConfig, "from_env", lambda: cfg)
    client = app.test_client()
    key = str(uuid4())
    old = client.post("/api/messages", json={"text": "old", "client_request_id": key})
    assert old.status_code == 202
    old_id = old.json["user_message"]["id"]
    started_at = old.json["user_message"]["processing_started_at"]
    assert entered.wait(3)
    assert (
        client.post("/api/messages", json={"text": "old", "client_request_id": key}).json[
            "user_message"
        ]["id"]
        == old_id
    )
    # A new question must complete even while the first is still inside the model call.
    new = client.post("/api/messages", json={"text": "new", "client_request_id": str(uuid4())})
    assert new.status_code == 202
    wait_status(client, new.json["user_message"]["id"], "completed")
    active = client.get(f"/api/messages/{old_id}").json["user_message"]
    assert active["status"] == "processing"
    assert active["processing_started_at"] == started_at
    assert client.post(f"/api/messages/{old_id}/stop").json["user_message"]["status"] == "stopping"
    release.set()
    wait_status(client, old_id, "paused")
    # Inspect state with a brand-new connection: persistence is not process-local memory.
    from sqlalchemy import select

    from app.extensions import db
    from app.models import MessageRequest

    with app.app_context():
        run_id = db.session.scalar(
            select(MessageRequest.id).where(MessageRequest.user_message_id == old_id)
        )
    with PostgresSaver.from_conn_string(
        cfg.database_url.replace("postgresql+psycopg://", "postgresql://")
    ) as saver:
        checkpoint = saver.get_tuple({"configurable": {"thread_id": str(run_id)}})
        assert checkpoint.checkpoint["channel_values"]["prepared"]["query"] == "old"
    assert client.post(f"/api/messages/{old_id}/resume").status_code == 202
    # Duplicate resume must not create a second worker/answer.
    client.post(f"/api/messages/{old_id}/resume")
    completed = wait_status(client, old_id, "completed")
    assert completed["assistant_message"]["processing_seconds"] >= 0
    assert calls.count("old") == 1
    assert calls.count("new") == 1
    page = client.get("/api/messages").json["messages"]
    answers = [m for m in page if m["role"] == "assistant"]
    assert len(answers) == 2
    assert completed["assistant_message"] in answers


def test_control_cannot_access_another_user(app):
    client = app.test_client()
    assert client.post(f"/api/messages/{uuid4()}/stop").status_code == 404


def test_abandoned_run_becomes_resumable(app):
    from datetime import timedelta

    from sqlalchemy import select

    from app.extensions import db
    from app.models import Message, MessageRequest, utc_now

    user_id = app.config["TEST_USER_ID"]
    with app.app_context():
        question = Message(user_id=user_id, role="user", content="abandoned", status="processing")
        attempt = MessageRequest(
            user_id=user_id,
            client_request_id=uuid4(),
            payload_hash="test",
            user_message=question,
            state="processing",
            updated_at=utc_now() - timedelta(minutes=5),
        )
        db.session.add_all([question, attempt])
        db.session.commit()
        message_id = question.id
    response = app.test_client().get("/api/messages")
    assert response.status_code == 200
    assert (
        next(m for m in response.json["messages"] if m["id"] == str(message_id))["status"]
        == "paused"
    )
    with app.app_context():
        assert (
            db.session.scalar(
                select(MessageRequest.state).where(MessageRequest.user_message_id == message_id)
            )
            == "paused"
        )


def test_foreign_message_is_hidden(app):
    from app.extensions import db
    from app.models import Message, MessageRequest

    with app.app_context():
        stranger = uuid4()
        question = Message(user_id=stranger, role="user", content="private", status="paused")
        attempt = MessageRequest(
            user_id=stranger,
            client_request_id=uuid4(),
            payload_hash="test",
            user_message=question,
            state="paused",
        )
        db.session.add_all([question, attempt])
        db.session.commit()
        message_id = question.id
    client = app.test_client()
    assert client.get(f"/api/messages/{message_id}").status_code == 404
    assert client.post(f"/api/messages/{message_id}/resume").status_code == 404


def test_background_team_branch_receives_authenticated_user(app, monkeypatch, semantic_model):
    from unittest.mock import Mock

    import app.services.runs as runs
    from agent.schemas import GenerationResult
    from app.team_seed import sync_team

    with app.app_context():
        sync_team()
    cfg = AgentConfig(
        database_url=os.environ["TEST_DATABASE_URL"],
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    llm = SimpleNamespace(
        structured=Mock(
            return_value=GenerationResult(
                content="В команде Продуктовая платформа 8 участников.",
                status="answered",
                source_ids=["T1"],
            )
        )
    )

    def make_agent(config, **kwargs):
        agent = Agent(config, llm=llm, **kwargs)
        semantic_model(agent, "get_my_team")
        return agent

    monkeypatch.setattr(runs, "Agent", make_agent)
    monkeypatch.setattr(runs.AgentConfig, "from_env", lambda: cfg)
    client = app.test_client()
    response = client.post(
        "/api/messages", json={"text": "какая у меня команда", "client_request_id": str(uuid4())}
    )
    assert response.status_code == 202
    result = wait_status(client, response.json["user_message"]["id"], "completed")
    assert result["assistant_message"]["status"] == "answered"
    records = llm.structured.call_args.args[1]["RECORDS"]
    assert records[0]["data"]["teams"][0]["name"] == "Продуктовая платформа"
    assert len(records[0]["data"]["teams"][0]["members"]) == 8

from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app import routes
from app.app import create_app


@pytest.mark.parametrize(
    ("method", "path", "payload", "status", "code"),
    [
        ("POST", "/api/messages", None, 415, "UNSUPPORTED_MEDIA_TYPE"),
        (
            "POST",
            "/api/messages",
            {"text": "x" * 10001, "client_request_id": str(uuid4())},
            413,
            "MESSAGE_TOO_LARGE",
        ),
        (
            "POST",
            "/api/messages",
            {"text": "Вопрос", "client_request_id": "no"},
            400,
            "INVALID_REQUEST",
        ),
        ("POST", "/api/messages/no/retry", {}, 400, "INVALID_REQUEST"),
        ("POST", f"/api/messages/{uuid4()}/retry", None, 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("POST", f"/api/messages/{uuid4()}/retry", {}, 400, "INVALID_REQUEST"),
        ("POST", f"/api/messages/{uuid4()}/unknown", {}, 404, "INVALID_REQUEST"),
        ("GET", "/api/adaptation?track=unknown", None, 400, "INVALID_REQUEST"),
        ("POST", "/api/adaptation/archive", None, 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("POST", "/api/adaptation/archive", {"task_ids": []}, 400, "INVALID_REQUEST"),
        ("PATCH", "/api/adaptation/tasks/item", None, 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("PATCH", "/api/adaptation/tasks/item", {"completed": "true"}, 400, "INVALID_REQUEST"),
        ("POST", "/api/leave-drafts/invalid/delete", {}, 404, "LEAVE_DRAFT_NOT_FOUND"),
        ("GET", "/api/unknown", None, 404, "NOT_FOUND"),
        ("DELETE", "/api/health", None, 405, "METHOD_NOT_ALLOWED"),
    ],
)
def test_api_errors_return_stable_json(client, method, path, payload, status, code):
    response = client.open(path, method=method, json=payload)
    assert response.status_code == status
    assert response.json["error"]["code"] == code
    assert UUID(response.json["request_id"])
    assert response.json["user_message_id"] is None
    if status == 405:
        assert "GET" in response.headers["Allow"]


def test_database_failure_is_reported_as_retryable(client, monkeypatch):
    def unavailable(*args):
        raise OperationalError(None, None, RuntimeError("synthetic connection failure"))

    monkeypatch.setattr(routes, "get_message_page", unavailable)
    response = client.get("/api/messages")
    assert response.status_code == 503
    assert response.json["error"]["code"] == "DATABASE_UNAVAILABLE"
    assert response.json["error"]["retryable"] is True


def test_serves_health_and_built_web_assets(make_app, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<title>Тестовый чат</title>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "main.js").write_text("export {}", encoding="utf-8")
    (tmp_path / "icon.svg").write_text("<svg/>", encoding="utf-8")
    monkeypatch.setenv("WEB_DIST", str(tmp_path))
    client = make_app().test_client()
    assert client.get("/api/health").json == {"status": "ok"}
    assert client.get("/").get_data(as_text=True) == "<title>Тестовый чат</title>"
    assert client.get("/assets/main.js").get_data(as_text=True) == "export {}"
    assert client.get("/icon.svg").get_data(as_text=True) == "<svg/>"
    assert client.get("/knowledge/mission-and-values.md").status_code == 200
    assert client.get("/knowledge/../../.env").status_code == 404


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PROCESSING_TIMEOUT_SECONDS", "0"),
        ("AGENT_HISTORY_LIMIT", "bad"),
        ("TEST_USER_ROLE", "unknown"),
        ("ADAPTATION_START_DATE", "2024-02-30"),
        ("TEST_USER_ID", "not-a-uuid"),
    ],
)
def test_startup_rejects_invalid_settings(monkeypatch, key, value):
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg:///unused_test")
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match=key):
        create_app()

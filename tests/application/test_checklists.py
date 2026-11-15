from datetime import UTC, datetime

from app.services import adaptation


def test_checklist_progress_is_persistent_and_isolated_by_track_and_user(
    client, make_app, monkeypatch
):
    monkeypatch.setattr(adaptation, "utc_now", lambda: datetime(2024, 3, 1, tzinfo=UTC))
    plan = client.get("/api/adaptation").json
    backend = client.get("/api/adaptation?track=backend").json
    assert plan["audience"] == "intern"
    assert plan["started_on"] == "2024-01-31"
    assert plan["current_stage"] == 3
    assert backend["current_stage"] == 3
    first = next(item for item in plan["items"] if item["stage"] == 0)
    later = next(item for item in plan["items"] if item["stage"] == 4)
    assert plan["progress"]["completed"] == 0

    for item in (first, later):
        response = client.patch(
            f"/api/adaptation/tasks/{item['id']}",
            json={"completed": True, "expected_completed": False},
        )
        assert response.status_code == 200

    url = f"/api/adaptation/tasks/{first['id']}"
    stale = client.patch(url, json={"completed": False, "expected_completed": False})
    assert (stale.status_code, stale.json["error"]["code"]) == (409, "CHECKLIST_CONFLICT")
    assert (
        client.patch(url, json={"completed": False, "expected_completed": True}).status_code == 200
    )
    saved = client.get("/api/adaptation").json
    assert [item["id"] for item in saved["items"]] == [item["id"] for item in plan["items"]]
    completed = [item for item in saved["items"] if item["completed"]]
    assert [item["id"] for item in completed] == [later["id"]]
    assert completed[0]["completed_at"]
    other = make_app().test_client()
    assert other.get("/api/adaptation").json["progress"]["completed"] == 0

    backend_id = backend["items"][0]["id"]
    backend_url = f"/api/adaptation/tasks/{backend_id}"
    assert client.patch(backend_url, json={"completed": True}).status_code == 404
    changed = client.patch(f"{backend_url}?track=backend", json={"completed": True})
    assert changed.json["progress"]["completed"] == 1
    assert client.get("/api/adaptation").json == saved


def test_legacy_archive_validates_selection_and_keeps_checklist_visible(client):
    path = "/api/adaptation/archive"
    item = client.get("/api/adaptation").json["items"][0]
    missing = client.post(path, json={"task_ids": ["synthetic-missing-task"]})
    assert (missing.status_code, missing.json["error"]["code"]) == (404, "CHECKLIST_TASK_NOT_FOUND")
    pending = client.post(path, json={"task_ids": [item["id"]]})
    assert (pending.status_code, pending.json["error"]["code"]) == (
        409,
        "CHECKLIST_TASK_NOT_COMPLETED",
    )
    completed = client.patch(f"/api/adaptation/tasks/{item['id']}", json={"completed": True})
    assert completed.status_code == 200
    archived = client.post(path, json={"task_ids": [item["id"]]})
    assert archived.json == completed.json == client.get("/api/adaptation").json


def test_unavailable_checklist_can_be_retried(make_app, monkeypatch):
    monkeypatch.setenv("TEST_USER_ROLE", "mentor")
    application = make_app()
    response = application.test_client().get("/api/adaptation?track=backend")
    assert response.status_code == 503
    assert response.json["error"]["code"] == "CHECKLIST_NOT_CONFIGURED"
    assert response.json["error"]["retryable"] is True

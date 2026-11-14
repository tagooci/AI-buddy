import os
from datetime import timedelta
from uuid import uuid4

import pytest


def test_plan_keeps_old_completed_and_future_tasks_and_checks_conflicts(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.setenv("TEST_USER_ID", str(uuid4()))
    from sqlalchemy import select

    from app.app import create_app
    from app.extensions import db
    from app.models import AdaptationCompletion, AdaptationProfile, utc_now

    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    try:
        initial = client.get("/api/adaptation").json
        assert initial["history"] == []
        first = next(t for t in initial["items"] if t["stage"] == 0)
        future = max(initial["items"], key=lambda t: t["stage"])
        ids = [t["id"] for t in initial["items"]]
        for task in (first, future):
            r = client.patch(
                "/api/adaptation/tasks/" + task["id"],
                json={"completed": True, "expected_completed": False},
            )
            assert r.status_code == 200
        with app.app_context(), db.session.begin():
            row = db.session.scalar(
                select(AdaptationCompletion).where(
                    AdaptationCompletion.task_id == first["id"],
                    AdaptationCompletion.user_id == app.config["TEST_USER_ID"],
                )
            )
            row.completed_at = utc_now() - timedelta(days=30)
            row.archived_at = utc_now()
            profile = db.session.get(AdaptationProfile, app.config["TEST_USER_ID"])
            profile.first_week_reopened = True
        current = client.get("/api/adaptation").json
        assert [t["id"] for t in current["items"]] == ids
        assert current["history"] == []
        assert (
            client.patch(
                "/api/adaptation/tasks/" + first["id"],
                json={"completed": True, "expected_completed": False},
            ).status_code
            == 409
        )
        result = client.patch(
            "/api/adaptation/tasks/" + first["id"],
            json={"completed": False, "expected_completed": True},
        ).json
        assert result["current_stage"] == initial["current_stage"]
        assert [t["id"] for t in result["items"]] == ids
        assert next(t for t in result["items"] if t["id"] == future["id"])["completed"]
    finally:
        app.extensions["answer_executor"]._pool.shutdown(wait=True)


def test_backend_progress_is_separate_and_all_sheet_rows_are_present(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.setenv("TEST_USER_ID", str(uuid4()))
    from app.app import create_app

    app = create_app()
    client = app.test_client()
    try:
        before = client.get("/api/adaptation").json
        backend = client.get("/api/adaptation?track=backend").json
        assert len(backend["items"]) == 32
        assert {t["stage"] for t in backend["items"]} == set(range(6))
        task = backend["items"][-1]
        assert (
            client.patch(
                "/api/adaptation/tasks/" + task["id"], json={"completed": True}
            ).status_code
            == 404
        )
        changed = client.patch(
            "/api/adaptation/tasks/" + task["id"] + "?track=backend",
            json={"completed": True, "expected_completed": False},
        )
        assert changed.status_code == 200
        assert changed.json["progress"]["completed"] == 1
        assert client.get("/api/adaptation").json["progress"] == before["progress"]
        assert client.get("/api/adaptation?track=unknown").status_code == 400
    finally:
        app.extensions["answer_executor"]._pool.shutdown(wait=True)

import json
from uuid import UUID

from sqlalchemy import select

from app import checklist_seed, team_seed, wsgi
from app.extensions import db
from contracts.team import OnboardingAssignment, Person


def test_wsgi_loads_catalog_and_team_for_demo_profile(make_app, monkeypatch, tmp_path):
    base = make_app()
    seed = tmp_path / "seed"
    seed.mkdir()
    team = {
        "id": "fixture-team",
        "name": "Тестовая команда",
        "members": [
            {"id": "alexander", "name": "Тестовый стажёр", "role": "Стажёр"},
            {"id": "fixture-mentor", "name": "Тестовый наставник", "role": "Наставник"},
        ],
        "relationships": [{"type": "mentor_of", "from": "fixture-mentor", "to": "alexander"}],
    }
    task = {
        "id": "fixture-task",
        "title": "Проверить тестовый проект",
        "description": "",
        "stage": 0,
        "position": 999,
    }
    (seed / "team.json").write_text(json.dumps(team), encoding="utf-8")
    (seed / "inter_checklist.json").write_text(json.dumps([task]), encoding="utf-8")
    monkeypatch.setattr(team_seed, "files", lambda package: tmp_path)
    monkeypatch.setattr(checklist_seed, "files", lambda package: tmp_path)
    monkeypatch.setattr(wsgi, "create_base_app", lambda: base)

    app = wsgi.create_app()
    assert app.test_cli_runner().invoke(args=["seed-team"]).exit_code == 0
    client = app.test_client()
    mark = client.patch("/api/adaptation/tasks/fixture-task", json={"completed": True})
    assert mark.status_code == 200
    task["title"] = "Уточнённое тестовое задание"
    (seed / "inter_checklist.json").write_text(json.dumps([task]), encoding="utf-8")
    wsgi.create_app()

    items = client.get("/api/adaptation").json["items"]
    saved = next(item for item in items if item["id"] == task["id"])
    assert saved["title"] == task["title"]
    assert saved["completed"] is True
    with app.app_context():
        person = db.session.get(Person, "alexander")
        assert person.user_id == UUID(app.config["TEST_USER_ID"])
        assignment = db.session.scalar(
            select(OnboardingAssignment).where(OnboardingAssignment.team_id == team["id"])
        )
        assert assignment.assignee_id == "fixture-mentor"

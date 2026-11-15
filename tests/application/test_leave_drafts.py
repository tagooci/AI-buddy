from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from agent.config import AgentConfig, _database_engine
from agent.leave_store import LeaveStore
from agent.tools.jira_leave import JiraLeaveTools
from app.extensions import db
from app.models import Message
from app.services import runs
from contracts.agent import AgentAnswer

PREVIEW = "- Название: Старое\n- Вид: Старый\n- Начало: —\n- Окончание: —"


@pytest.fixture
def draft(application):
    user = UUID(application.config["TEST_USER_ID"])
    with application.app_context(), db.session.begin():
        question = Message(
            user_id=user, role="user", status="completed", content="Оформить отсутствие"
        )
        answer = Message(
            user_id=user, role="assistant", status="answered", content=PREVIEW, reply_to=question
        )
        db.session.add_all([question, answer])
        db.session.flush()
        origin, preview = question.id, answer.id
    store = LeaveStore(_database_engine(AgentConfig.from_env().database_url))
    row = store.draft(user, origin, {"summary": "Старое"}, "synthetic-binding")
    return row["id"], f"/api/messages/{preview}"


def test_draft_edits_refresh_preview_and_delete_removes_it_from_list(client, draft, monkeypatch):
    draft_id, url = draft
    options = [
        SimpleNamespace(
            id="demo",
            label="Тестовый отпуск",
            model_dump=lambda: {
                "id": "demo",
                "label": "Тестовый отпуск",
            },
        )
    ]
    validated = []
    tools = SimpleNamespace(
        config=SimpleNamespace(kind_field="kind"),
        get_leave_fields=lambda: [SimpleNamespace(id="kind", options=options)],
        validate_leave_request=lambda **fields: validated.append(fields),
    )
    monkeypatch.setattr(JiraLeaveTools, "from_env", lambda: tools)
    assert client.get(f"{url}/leave-decision").json == {"state": "draft", "summary": "Старое"}
    renamed = client.post(f"{url}/leave-title", json={"summary": "Промежуточное название"})
    assert renamed.json == {"state": "draft", "summary": "Промежуточное название"}
    form = client.get(f"{url}/leave-edit")
    assert form.json["values"]["summary"] == "Промежуточное название"
    assert form.json["options"] == [{"id": "demo", "label": "Тестовый отпуск"}]
    fields = {
        "summary": "Итоговое название",
        "kind_id": "demo",
        "starts_at": "2030-06-01",
        "ends_at": "2030-06-03",
    }
    updated = client.post(f"{url}/leave-edit", json=fields)
    assert updated.json == {"state": "draft", "summary": fields["summary"]}
    assert validated == [fields]
    preview = client.get("/api/messages").json["messages"][-1]
    assert "Название: Итоговое название" in preview["content"]
    assert "Вид: Тестовый отпуск" in preview["content"]
    assert preview["confirmation"] == updated.json
    assert client.get("/api/leave-drafts").json["drafts"][0]["id"] == draft_id

    assert client.post(f"/api/leave-drafts/{draft_id}/delete").json == {"state": "deleted"}
    assert client.get("/api/leave-drafts").json == {"draft_count": 0, "drafts": []}
    locked = client.get(f"{url}/leave-edit")
    assert (locked.status_code, locked.json["error"]["code"]) == (409, "LEAVE_DRAFT_LOCKED")
    assert client.post(f"{url}/leave-title", json={"summary": "Снова"}).status_code == 409


def test_confirm_binds_owned_draft_and_preserves_idempotency(client, draft, jobs, monkeypatch):
    draft_id, url = draft
    trusted = []

    def graph(agent, saver, deadline):
        trusted.append(agent.trusted_leave_action)

    monkeypatch.setattr(runs, "build_graph", graph)
    monkeypatch.setattr(
        runs,
        "drive_graph",
        lambda *args: AgentAnswer(
            content="Тестовая отправка", status="answered", basis="tools", sources=[]
        ),
    )
    path = f"{url}/leave-decision"
    payload = {"decision": "confirm", "client_request_id": str(uuid4())}
    assert client.post(path, json={**payload, "draft_id": uuid4().hex}).status_code == 400
    accepted = client.post(path, json=payload)
    assert accepted.status_code == 202
    assert accepted.json["user_message"]["content"] == "Подтвердить отправку заявки"
    assert client.post(path, json=payload).status_code == 200
    assert len(jobs) == 1
    jobs.popleft()()
    assert trusted == [{"decision": "confirm", "draft_id": draft_id}]
    assert (
        client.post(path, json=payload).json["assistant_message"]["content"] == "Тестовая отправка"
    )


def test_other_profile_cannot_list_or_change_draft(draft, make_app):
    draft_id, url = draft
    other = make_app().test_client()
    assert other.get("/api/leave-drafts").json == {"draft_count": 0, "drafts": []}
    for response in (
        other.get(f"{url}/leave-decision"),
        other.post(
            f"{url}/leave-decision", json={"decision": "confirm", "client_request_id": str(uuid4())}
        ),
        other.get(f"{url}/leave-edit"),
        other.post(f"{url}/leave-title", json={"summary": "Чужое изменение"}),
        other.post(f"/api/leave-drafts/{draft_id}/delete"),
    ):
        assert (response.status_code, response.json["error"]["code"]) == (
            404,
            "LEAVE_DRAFT_NOT_FOUND",
        )


def test_invalid_edit_or_unavailable_form_leaves_saved_draft_untouched(client, draft, monkeypatch):
    from agent.clients.jira import JiraError

    _, url = draft
    tools = SimpleNamespace(
        config=SimpleNamespace(kind_field="kind"),
        get_leave_fields=lambda: [SimpleNamespace(id="kind", options=[])],
        validate_leave_request=lambda **fields: None,
    )
    monkeypatch.setattr(JiraLeaveTools, "from_env", lambda: tools)
    assert client.post(f"{url}/leave-title").status_code == 415
    assert client.post(f"{url}/leave-decision").status_code == 415
    assert client.post(f"{url}/leave-edit").status_code == 415
    assert client.post(f"{url}/leave-title", json={"summary": ""}).status_code == 400
    assert client.post(f"{url}/leave-edit", json={"summary": "Не хватает дат"}).status_code == 400
    payload = dict(
        summary="Две\nстроки",
        kind_id="demo",
        starts_at="2030-06-01T09:00:00Z",
        ends_at="2030-06-03T09:00:00Z",
    )
    assert client.post(f"{url}/leave-edit", json=payload).status_code == 400

    def fail():
        raise JiraError("JIRA_UNAVAILABLE", "Синтетический сбой")

    tools.get_leave_fields = fail
    response = client.get(f"{url}/leave-edit")
    assert (response.status_code, response.json["error"]["code"]) == (400, "JIRA_UNAVAILABLE")
    assert client.get(f"{url}/leave-decision").json == {"state": "draft", "summary": "Старое"}


def test_cannot_delete_draft_once_external_submission_has_started(client, draft, application):
    draft_id, url = draft
    user = UUID(application.config["TEST_USER_ID"])
    store = LeaveStore(_database_engine(AgentConfig.from_env().database_url))
    assert store.claim(user, draft_id)

    response = client.post(f"/api/leave-drafts/{draft_id}/delete")
    assert (response.status_code, response.json["error"]["code"]) == (
        409,
        "LEAVE_DRAFT_ALREADY_SENT",
    )
    assert client.get(f"{url}/leave-decision").json["state"] == "sending"

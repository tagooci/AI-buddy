from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from app.extensions import db
from app.models import MessageRequest
from app.services import runs
from contracts.agent import AgentAnswer, AgentError, AgentSource, TaskResult


def submit(client, text, key=None):
    return client.post(
        "/api/messages", json={"text": text, "client_request_id": str(key or uuid4())}
    )


def test_persists_answer_sources_and_partial_result_without_duplicate_question(
    client, jobs, monkeypatch
):
    source = AgentSource(
        title="Тестовая инструкция",
        document_path="fixture.md",
        section="Старт",
        url="https://example.test/fixture.md",
        version="v1",
        quote="Откройте тестовый проект.",
    )
    result = AgentAnswer(
        content=source.quote,
        status="answered",
        sources=[source],
        task_results=[
            TaskResult(question="Инструкция", state="complete", content=source.quote),
            TaskResult(question="Задачи", state="unavailable", content="Источник недоступен"),
        ],
    )
    monkeypatch.setattr(runs, "drive_graph", lambda *args: result)
    key = uuid4()
    submitted = submit(client, "С чего начать?", key)
    assert submitted.status_code == 202
    question = submitted.json["user_message"]
    assert question["status"] == "processing"
    assert question["processing_started_at"]
    replay = submit(client, question["content"], key)
    assert replay.status_code == 200
    assert replay.json == submitted.json
    assert len(jobs) == 1
    jobs.popleft()()

    complete = client.get(f"/api/messages/{question['id']}").json
    assert complete["user_message"]["status"] == "completed"
    answer = complete["assistant_message"]
    assert answer["reply_to_id"] == question["id"]
    assert answer["sources"] == [
        {"title": source.title, "section": source.section, "url": source.url}
    ]
    assert answer["partial"] is True
    assert [task["state"] for task in answer["task_results"]] == ["complete", "unavailable"]
    assert answer["processing_seconds"] >= 0
    assert submit(client, question["content"], key).json == complete
    conflict = submit(client, "Другой вопрос", key)
    assert (conflict.status_code, conflict.json["error"]["code"]) == (409, "IDEMPOTENCY_CONFLICT")
    latest = client.get("/api/messages?limit=1").json
    assert [item["id"] for item in latest["messages"]] == [answer["id"]]
    older = client.get("/api/messages", query_string={"before": latest["next_before"]}).json
    assert [item["id"] for item in older["messages"]] == [question["id"]]
    assert older["next_before"] is None


def test_stop_and_resume_only_the_selected_question(client, jobs):
    first = submit(client, "Первый").json["user_message"]["id"]
    second = submit(client, "Второй").json["user_message"]["id"]
    url = f"/api/messages/{first}"
    assert client.post(f"{url}/stop").json["user_message"]["status"] == "stopping"
    jobs.popleft()()
    assert client.get(url).json["user_message"]["status"] == "paused"
    assert client.get(f"/api/messages/{second}").json["user_message"]["status"] == "processing"
    assert client.post(f"{url}/resume").json["user_message"]["status"] == "processing"
    jobs.popleft()()
    jobs.popleft()()
    assert client.get(url).json["assistant_message"]["reply_to_id"] == first
    assert client.get(f"/api/messages/{second}").json["assistant_message"]["reply_to_id"] == second


def test_saturated_executor_keeps_question_resumable(client, application, jobs, monkeypatch):
    executor = application.extensions["answer_executor"]
    with monkeypatch.context() as patch:
        patch.setattr(executor, "submit", lambda callback: False)
        response = submit(client, "Вопрос при занятом исполнителе")
    assert response.status_code == 202
    question = response.json["user_message"]
    assert question["status"] == "paused"
    resumed = client.post(f"/api/messages/{question['id']}/resume")
    assert resumed.status_code == 202


def test_failed_request_can_be_retried_with_same_question(client, jobs, monkeypatch):
    def fail(*args):
        raise AgentError("GITHUB_RATE_LIMIT", "Синтетическая ошибка")

    key = uuid4()
    question = submit(client, "Проверить PR", key).json["user_message"]
    url = f"/api/messages/{question['id']}"
    with monkeypatch.context() as patch:
        patch.setattr(runs, "drive_graph", fail)
        jobs.popleft()()
    failed = client.get(url).json
    assert failed["user_message"]["status"] == "failed"
    assert failed["user_message"]["error_code"] == "GITHUB_RATE_LIMIT"
    assert "assistant_message" not in failed
    replay = submit(client, question["content"], key)
    assert replay.status_code == 429
    assert replay.json["user_message_id"] == question["id"]

    payload = {"client_request_id": str(uuid4())}
    assert client.post(f"{url}/retry", json=payload).status_code == 202
    assert client.post(f"{url}/retry", json=payload).status_code == 200
    assert len(jobs) == 1
    jobs.popleft()()
    assert client.get(url).json["assistant_message"]["reply_to_id"] == question["id"]
    rejected = client.post(f"{url}/retry", json={"client_request_id": str(uuid4())})
    assert (rejected.status_code, rejected.json["error"]["code"]) == (409, "RETRY_NOT_ALLOWED")


def test_invalid_agent_result_never_enters_history(client, jobs, monkeypatch):
    monkeypatch.setattr(
        runs, "drive_graph", lambda *args: {"content": "", "status": "answered", "sources": []}
    )
    question = submit(client, "Тестовый вопрос").json["user_message"]
    jobs.popleft()()
    history = client.get("/api/messages").json["messages"]
    assert [(item["id"], item["status"]) for item in history] == [(question["id"], "failed")]


def test_history_read_recovers_abandoned_request(client, jobs, application):
    question = submit(client, "Прерванный вопрос").json["user_message"]
    with application.app_context(), db.session.begin():
        db.session.execute(
            update(MessageRequest)
            .where(MessageRequest.user_message_id == UUID(question["id"]))
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
    history = client.get("/api/messages").json["messages"]
    assert history[0]["status"] == "paused"
    assert client.post(f"/api/messages/{question['id']}/resume").status_code == 202


def test_context_reset_hides_old_turns_from_agent_and_preserves_ui_history(
    client, jobs, monkeypatch
):
    calls = []

    def reply(graph, thread, question, history, should_pause):
        calls.append((question, [turn.content for turn in history]))
        return AgentAnswer(content="Ответ", status="answered", basis="tools", sources=[])

    monkeypatch.setattr(runs, "drive_graph", reply)
    for question in ("До сброса", "Уточнение"):
        assert submit(client, question).status_code == 202
        jobs.popleft()()
    for _ in range(2):
        assert client.post("/api/messages/reset-context").json == {"status": "ok"}
    assert submit(client, "После сброса").status_code == 202
    jobs.popleft()()
    assert calls == [("До сброса", []), ("Уточнение", ["До сброса", "Ответ"]), ("После сброса", [])]
    assert len(client.get("/api/messages").json["messages"]) == 6


def test_other_profile_cannot_read_or_control_message(client, jobs, make_app):
    question = submit(client, "Личный вопрос").json["user_message"]
    other = make_app().test_client()
    url = f"/api/messages/{question['id']}"
    assert other.get("/api/messages").json["messages"] == []
    for response in (
        other.get(url),
        other.post(f"{url}/stop"),
        other.post(f"{url}/resume"),
        other.post(f"{url}/retry", json={"client_request_id": str(uuid4())}),
    ):
        assert (response.status_code, response.json["error"]["code"]) == (404, "MESSAGE_NOT_FOUND")
    assert client.get(url).json["user_message"]["status"] == "processing"


@pytest.mark.parametrize("text", [" ", "\x00", None, 42, ""])
def test_rejects_invalid_message_text(client, text):
    response = submit(client, text)
    assert (response.status_code, response.json["error"]["code"]) == (400, "INVALID_REQUEST")


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=101", "limit=1&limit=2", "limit=abc", "before=%%"]
)
def test_rejects_invalid_history_parameters(client, query):
    response = client.get(f"/api/messages?{query}")
    assert (response.status_code, response.json["error"]["code"]) == (400, "INVALID_REQUEST")


def test_real_background_worker_leaves_chat_available_while_agent_waits(
    client, application, monkeypatch
):
    from threading import Event

    waiting = Event()
    release = Event()

    def reply(graph, thread, question, history, should_pause):
        if question == "Медленный вопрос":
            waiting.set()
            assert release.wait(5)
        return AgentAnswer(content="Готово", status="answered", basis="tools", sources=[])

    monkeypatch.setattr(runs, "drive_graph", reply)
    try:
        first = submit(client, "Медленный вопрос")
        assert first.status_code == 202
        assert waiting.wait(5)
        second = submit(client, "Новый вопрос")
        assert second.status_code == 202
        history = client.get("/api/messages").json
        first_id = first.json["user_message"]["id"]
        assert (
            next(item for item in history["messages"] if item["id"] == first_id)["status"]
            == "processing"
        )
    finally:
        release.set()
        application.extensions["answer_executor"]._pool.shutdown(wait=True)

    for response in (first, second):
        question_id = response.json["user_message"]["id"]
        status = client.get(f"/api/messages/{question_id}").json
        assert status["assistant_message"]["reply_to_id"] == question_id


def test_late_answer_after_deadline_is_discarded_and_replay_reports_timeout(
    client, jobs, monkeypatch
):
    key = uuid4()
    response = submit(client, "Ответ после дедлайна", key)
    assert response.status_code == 202
    question = response.json["user_message"]

    def reply_after_deadline(*args):
        with db.session.begin():
            db.session.execute(
                update(MessageRequest)
                .where(MessageRequest.user_message_id == UUID(question["id"]))
                .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
            )
        return AgentAnswer(content="Поздний ответ", status="answered", basis="tools", sources=[])

    monkeypatch.setattr(runs, "drive_graph", reply_after_deadline)
    jobs.popleft()()

    status = client.get(f"/api/messages/{question['id']}").json
    assert status["user_message"]["status"] == "failed"
    assert "assistant_message" not in status
    replay = submit(client, question["content"], key)
    assert (replay.status_code, replay.json["error"]["code"]) == (504, "AGENT_TIMEOUT")
    assert replay.json["user_message_id"] == question["id"]
    assert not jobs

from datetime import UTC, datetime
from uuid import uuid4

from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import create_engine, delete, text
from sqlalchemy.orm import Session

from agent.dialogue import load_entities
from app.models import Message, MessageRequest


def test_checkpoint_memory_recovers_own_entities_and_honors_context_reset(database_url):
    engine = create_engine(database_url)
    user, other = uuid4(), uuid4()
    first, foreign, current = uuid4(), uuid4(), uuid4()
    prior_run, foreign_run = uuid4(), uuid4()
    early = datetime(2030, 5, 1, tzinfo=UTC)
    late = datetime(2030, 5, 2, tzinfo=UTC)
    with Session(engine) as session, session.begin():
        for uid, message_id, created in [
            (user, first, early),
            (other, foreign, early),
            (user, current, late),
        ]:
            session.add(
                Message(
                    id=message_id,
                    user_id=uid,
                    role="user",
                    content="Тестовый запрос",
                    status="completed",
                    created_at=created,
                )
            )
        session.flush()
        for uid, message_id, run_id in [(user, first, prior_run), (other, foreign, foreign_run)]:
            session.add(
                MessageRequest(
                    id=run_id,
                    user_id=uid,
                    user_message_id=message_id,
                    client_request_id=uuid4(),
                    state="completed",
                    payload_hash="fixture",
                )
            )

    try:
        own_records = [
            {"kind": "github_pr_list", "data": {"numbers": [7, 11]}},
            {
                "kind": "jira",
                "data": {"items": [{"id": 1, "name": "Тестовая доска", "type": "scrum"}]},
            },
            {
                "kind": "jira_task",
                "data": {"key": "DEMO-7", "summary": "Тестовая задача", "status": "old"},
            },
        ]
        foreign_records = [
            {"kind": "jira_task", "data": {"key": "OTHER-7", "summary": "Чужая задача"}}
        ]
        dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        with PostgresSaver.from_conn_string(dsn) as saver:
            for thread, channel, records in [
                (prior_run, "entity_records", own_records),
                (foreign_run, "tool_records", foreign_records),
            ]:
                checkpoint = empty_checkpoint()
                version = saver.get_next_version(None, None)
                checkpoint["channel_values"][channel] = records
                checkpoint["channel_versions"][channel] = version
                saver.put(
                    {"configurable": {"thread_id": str(thread), "checkpoint_ns": ""}},
                    checkpoint,
                    {},
                    {channel: version},
                )

        recovered = load_entities(engine.begin, user, current)
        assert recovered["github_pr_list"] == [7, 11]
        assert recovered["boards"] == [{"id": 1, "name": "Тестовая доска"}]
        assert {"key": "DEMO-7", "summary": "Тестовая задача"} in recovered["entities"]
        assert all(
            row.get("key") != "OTHER-7" and "status" not in row for row in recovered["entities"]
        )
        assert load_entities(engine.begin, user, current, reset_at=early) == {
            "boards": [],
            "entities": [],
        }
    finally:
        with engine.begin() as connection:
            params = {"threads": [str(prior_run), str(foreign_run)]}
            connection.execute(
                text("DELETE FROM checkpoint_blobs WHERE thread_id = ANY(:threads)"), params
            )
            connection.execute(
                text("DELETE FROM checkpoints WHERE thread_id = ANY(:threads)"), params
            )
            connection.execute(delete(Message).where(Message.id.in_([first, foreign, current])))
        engine.dispose()

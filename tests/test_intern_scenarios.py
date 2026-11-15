"""Execution/grounding tests; model planning quality is evaluated separately."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent.config import AgentConfig
from agent.schemas import (
    AgentSource,
    GenerationResult,
    JiraRequest,
    RequestTask,
    ToolSelection,
    UnderstoodRequest,
)
from agent.service import Agent


@pytest.mark.parametrize("scenario", ["first_task", "mentor_meeting"])
def test_scenario_synthesizes_real_step_records(monkeypatch, scenario):
    import agent.graph as graph

    first_task = scenario == "first_task"
    source = AgentSource(
        title="ABC-7: Добавить тест", document_path="jira/ABC-7", section="Jira",
        url="https://example.org/ABC-7", version="1", quote="Добавить тест",
    ).model_dump()
    jira = [
        {"id": "J1", "kind": "jira", "data": {"returned_count": 1}},
        {"id": "J2", "kind": "jira_task", "data": {
            "key": "ABC-7", "summary": "Добавить тест", "status": "Open"}, "source": source},
    ]
    onboarding = [{"id": "A1", "kind": "onboarding", "data": {
        "configured": True, "completed": 0, "total": 1,
        "items": [{"title": "Пройти код-ревью", "track": "backend", "completed": False}],
    }}]
    team = [{"id": "T1", "kind": "team", "data": {
        "teams": [{"name": "Платформа", "members": [{"name": "Анна", "role": "наставник"}]}],
    }}]
    tasks = [
        RequestTask(question="Мои задачи" if first_task else "Мой прогресс",
                    required_facts=["текущее состояние"], response_kind="list",
                    tool="read_jira" if first_task else "read_onboarding",
                    jira=JiraRequest() if first_task else None),
        RequestTask(question="Моя команда", required_facts=["наставник"],
                    tool="get_my_team", response_kind="list"),
        RequestTask(question="План работы" if first_task else "Повестка встречи",
                    required_facts=["следующие шаги"], mode="synthesize", depends_on=[0, 1]),
    ]
    expected_ids = {"step0_J1", "step0_J2", "step1_T1"} if first_task else {
        "step0_A1", "step1_T1",
    }

    def model(prompt, payload, schema, deadline):
        if schema is UnderstoodRequest:
            return UnderstoodRequest(question="Помоги подготовиться", required_facts=["план"],
                                     tasks=tasks)
        if schema is ToolSelection:
            raise AssertionError("Independent reads should use the planner's selection")
        if schema is GenerationResult:
            records = payload["RECORDS"]
            assert {r["id"] for r in records} == expected_ids
            assert any("Анна" in str(r) for r in records)
            return GenerationResult(content="Обсудите план с Анной.", status="answered",
                                    source_ids=sorted(expected_ids))
        raise AssertionError(schema)

    monkeypatch.setattr(graph, "read_jira", lambda *a: jira)
    monkeypatch.setattr(graph, "read_team", lambda *a: team)
    monkeypatch.setattr(graph, "read_onboarding", lambda *a: onboarding)
    cfg = AgentConfig(database_url="postgresql://unused", llm_base_url="http://localhost/v1",
                      llm_model="test", embedding_base_url="http://localhost/v1",
                      embedding_model="test", embedding_dimensions=2)
    agent = Agent(cfg, connect=lambda: None, llm=SimpleNamespace(structured=model))
    answer = agent.answer("Помоги подготовиться", [])
    assert len(answer.task_results) == 3
    assert all(result.state == "complete" for result in answer.task_results)
    assert "Обсудите план с Анной" in answer.content
    if first_task:
        assert answer.sources[0].url == source["url"]


def test_onboarding_reads_only_current_user(monkeypatch):
    import os
    from datetime import date

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from agent.schemas import Deadline
    from agent.tools.onboarding import get_my_onboarding
    from app.models import AdaptationCompletion, AdaptationProfile, AdaptationTask

    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required")
    engine = create_engine(url)
    user, other = uuid4(), uuid4()
    try:
        with Session(engine) as session:
            task = session.scalar(select(AdaptationTask).where(AdaptationTask.audience == "intern"))
            assert task is not None
            task_id = task.id
            session.add_all([AdaptationProfile(user_id=uid, audience="intern",
                                              started_on=date.today()) for uid in [user, other]])
            session.flush()
            session.add(AdaptationCompletion(user_id=other, task_id=task_id))
            session.commit()
        result = get_my_onboarding(user, session_factory=lambda: Session(engine),
                                   deadline=Deadline.after(5))
        assert result["completed"] == 0
        other_result = get_my_onboarding(other, session_factory=lambda: Session(engine),
                                         deadline=Deadline.after(5))
        assert other_result["completed"] == 1
        missing = get_my_onboarding(uuid4(), session_factory=lambda: Session(engine),
                                   deadline=Deadline.after(5))
        assert missing["configured"] is False
        with pytest.raises(Exception, match="пользователь"):
            get_my_onboarding(None, session_factory=Mock(), deadline=Deadline.after(5))
    finally:
        with Session(engine) as session:
            for uid in [user, other]:
                profile = session.get(AdaptationProfile, uid)
                if profile:
                    session.delete(profile)
            session.commit()
        engine.dispose()


def test_compact_evidence_keeps_completed_and_pending_facts_without_transport_metadata():
    from copy import deepcopy

    from agent.evidence import model_records
    records = [{"id": "A1", "kind": "onboarding", "data": {
        "configured": True, "completed": 1, "total": 2,
        "items": [
            {"id": "first", "title": "Доступы", "track": "adaptation", "completed": True},
            {"id": "second", "title": "Ревью", "track": "backend", "completed": False},
        ],
    }}]
    before = deepcopy(records)
    compact = model_records(records)
    assert compact[0]["data"]["tracks"]["adaptation"]["completed"] == ["Доступы"]
    assert compact[0]["data"]["tracks"]["backend"]["pending"] == ["Ревью"]
    assert records == before


def test_document_evidence_keeps_distinct_source_ids_across_steps():
    from agent.evidence import dependency_evidence, snapshot_evidence
    evidence = []
    for name in ["guide-a", "guide-b"]:
        evidence.append(snapshot_evidence({
            "records": [{"id": "S1", "content": name}],
            "sources": {"S1": {"title": name}},
        }))
    result = dependency_evidence({"task": {"depends_on": [0, 1]}, "task_evidence": evidence})
    assert [r["id"] for r in result] == ["step0_S1", "step1_S1"]
    assert [r["source"]["title"] for r in result] == ["guide-a", "guide-b"]


def test_internal_record_labels_are_removed_without_touching_task_keys():
    from agent.evidence import without_record_labels
    assert without_record_labels(
        "Задача SCRUM-3 (step0_J2). Наставник (step1_T1).",
        ["step0_J2", "step1_T1"],
    ) == "Задача SCRUM-3. Наставник."
    assert without_record_labels("См. (раздел 2).", ["step0_J2"]) == "См. (раздел 2)."


def test_compact_team_preserves_assignment_to_current_user_only():
    from agent.evidence import model_records
    records = [{"id": "T1", "kind": "team", "data": {"teams": [{
        "name": "Платформа", "current_member_id": "intern",
        "members": [
            {"id": "lead", "name": "Илья", "role": "Тимлид"},
            {"id": "mentor", "name": "Максим", "role": "Разработчик"},
        ],
        "relationships": [
            {"type": "mentor", "from": "mentor", "to": "intern"},
            {"type": "mentor", "from": "lead", "to": "another-intern"},
        ],
    }]}}]
    members = model_records(records)[0]["data"]["teams"][0]["members"]
    assert "relationship_to_user" not in members[0]
    assert members[1]["relationship_to_user"] == ["mentor"]

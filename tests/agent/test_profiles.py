from datetime import UTC, date, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from agent.schemas import Deadline, RequestTask, UnderstoodRequest
from agent.service import Agent
from agent.tools.onboarding import get_my_onboarding
from agent.tools.team import get_my_team
from app.models import AdaptationCompletion, AdaptationProfile, AdaptationTask
from contracts.team import OnboardingAssignment, Person, Team, TeamMembership


def list_model(question, tool):
    model = Mock()
    model.structured.return_value = UnderstoodRequest(
        question=question,
        required_facts=["Список"],
        tasks=[
            RequestTask(
                question=question,
                required_facts=["Список"],
                tool=tool,
                response_kind="list",
            )
        ],
    )
    return model


@pytest.fixture
def profile_db(database_url):
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def test_onboarding_read_reports_no_profile_and_never_uses_another_users_progress(
    profile_db, config
):
    user, other = uuid4(), uuid4()

    def factory():
        return Session(profile_db)

    with factory() as session, session.begin():
        task_id = session.scalar(
            select(AdaptationTask.id).where(AdaptationTask.audience == "intern").limit(1)
        )
        session.add(
            AdaptationProfile(
                user_id=user, audience="intern", started_on=date(2030, 5, 1), unlocked_stage=0
            )
        )
        session.flush()
        session.add(
            AdaptationCompletion(user_id=user, task_id=task_id, completed_at=datetime.now(UTC))
        )

    try:
        no_profile = get_my_onboarding(other, session_factory=factory, deadline=Deadline.after(5))
        assert no_profile["configured"] is False
        assert no_profile["items"] == []
        own = get_my_onboarding(user, session_factory=factory, deadline=Deadline.after(5))
        assert own["started_on"] == "2030-05-01"
        assert own["completed"] == 1
        assert {item["id"] for item in own["items"] if item["completed"]} == {task_id}
        question = "Перечисли пункты моего плана"
        for uid, status in [(user, "answered"), (other, "insufficient_context")]:
            model = list_model(question, "read_onboarding")
            answer = Agent(config, llm=model, user_id=uid, team_session_factory=factory).answer(
                question, []
            )
            assert answer.status == status
            if uid == user:
                assert "выполнено 1 из" in answer.content
        with factory() as session:
            assert session.get(AdaptationProfile, other) is None
    finally:
        with factory() as session, session.begin():
            session.execute(delete(AdaptationProfile).where(AdaptationProfile.user_id == user))


def test_team_read_includes_own_assignments_and_excludes_other_teams(profile_db, config):
    user, peer, outsider, stranger = (uuid4() for _ in range(4))
    group, unrelated = uuid4().hex, uuid4().hex
    people = [
        (user.hex, user, "Стажёр"),
        (peer.hex, peer, "Коллега"),
        (outsider.hex, outsider, "Другой отдел"),
        ("mentor-" + group, None, "Наставник"),
    ]
    mentor = people[-1][0]
    with Session(profile_db) as session, session.begin():
        session.add_all(
            [Team(id=group, name="Тестовая команда"), Team(id=unrelated, name="Чужая команда")]
        )
        session.add_all([Person(id=key, user_id=uid, name=name) for key, uid, name in people])
        session.flush()
        session.add_all(
            [
                TeamMembership(team_id=group, person_id=key, role="Участник")
                for key in (user.hex, peer.hex, mentor)
            ]
        )
        session.add(TeamMembership(team_id=unrelated, person_id=outsider.hex, role="Участник"))
        session.flush()
        session.add_all(
            [
                OnboardingAssignment(
                    team_id=group, intern_id=user.hex, assignee_id=mentor, kind="mentor_of"
                ),
                OnboardingAssignment(
                    team_id=group, intern_id=peer.hex, assignee_id=mentor, kind="mentor_of"
                ),
            ]
        )

    try:

        def factory():
            return Session(profile_db)

        [team] = get_my_team(user, session_factory=factory, deadline=Deadline.after(5))
        assert team["id"] == group
        assert {member["id"] for member in team["members"]} == {user.hex, peer.hex, mentor}
        assert team["relationships"] == [{"type": "mentor_of", "from": mentor, "to": user.hex}]
        assert get_my_team(stranger, session_factory=factory, deadline=Deadline.after(5)) == []
        question = "Перечисли участников моей команды"
        result = Agent(
            config,
            llm=list_model(question, "get_my_team"),
            user_id=user,
            team_session_factory=factory,
        ).answer(question, [])
        assert result.status == "answered"
        assert all(name in result.content for name in ("Тестовая команда", "Наставник", "Стажёр"))
        assert "Чужая команда" not in result.content
    finally:
        with Session(profile_db) as session, session.begin():
            session.execute(delete(Team).where(Team.id.in_([group, unrelated])))
            session.execute(delete(Person).where(Person.id.in_([person[0] for person in people])))

"""Team context for the authenticated user."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
from sqlalchemy import and_, func, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from agent.schemas import AgentError, Deadline
from contracts.team import OnboardingAssignment, Person, Team, TeamMembership


def get_my_team(
    user_id: UUID,
    *,
    session_factory: Callable[[], Session],
    deadline: Deadline | None = None,
) -> list[dict[str, Any]]:
    """Return the user's team rosters and own onboarding assignments.

    Bind user_id from the authenticated request context. The factory must create
    an independent SQLAlchemy session. An empty list means no team membership.
    """
    deadline = deadline if deadline is not None else Deadline.after(10)
    deadline.remaining()
    viewer = aliased(Person)
    own = aliased(TeamMembership)
    statement = (
        select(Team, viewer.id, Person, TeamMembership, OnboardingAssignment)
        .select_from(viewer)
        .join(own, own.person_id == viewer.id)
        .join(Team, Team.id == own.team_id)
        .join(TeamMembership, TeamMembership.team_id == Team.id)
        .join(Person, Person.id == TeamMembership.person_id)
        .outerjoin(
            OnboardingAssignment,
            and_(
                OnboardingAssignment.team_id == Team.id,
                OnboardingAssignment.intern_id == viewer.id,
                OnboardingAssignment.assignee_id == Person.id,
            ),
        )
        .where(viewer.user_id == user_id)
        .order_by(Team.name, Team.id, Person.name, Person.id, OnboardingAssignment.kind)
    )

    teams: dict[str, Any] = {}
    try:
        with session_factory() as session:
            timeout_ms = max(1, int(deadline.remaining(10) * 1000))
            session.execute(select(func.set_config("statement_timeout", str(timeout_ms), True)))
            for team, viewer_id, person, membership, assignment in session.execute(statement):
                entry = teams.setdefault(
                    team.id,
                    {
                        "id": team.id,
                        "name": team.name,
                        "description": team.description,
                        "channel_url": team.channel_url,
                        "current_member_id": viewer_id,
                        "members": {},
                        "relationships": [],
                    },
                )
                fields = {
                    "id": person.id,
                    "name": person.name,
                    "role": membership.role,
                    "grade": person.grade,
                    "responsibilities": membership.responsibilities,
                    "work_contact": person.work_contact,
                }
                entry["members"][person.id] = {
                    key: value for key, value in fields.items() if value is not None
                }
                if assignment is not None:
                    entry["relationships"].append(
                        {
                            "type": assignment.kind,
                            "from": assignment.assignee_id,
                            "to": assignment.intern_id,
                        }
                    )
    except SQLAlchemyError as error:
        cause = error.orig if isinstance(error, DBAPIError) else None
        if isinstance(cause, psycopg.errors.QueryCanceled):
            raise AgentError(
                "AGENT_TIMEOUT", "Истекло время загрузки команды.", retryable=True
            ) from error
        if isinstance(cause, psycopg.errors.UndefinedTable):
            raise AgentError(
                "TEAM_NOT_READY", "Схема команды ещё не создана.", retryable=True
            ) from error
        if isinstance(cause, (psycopg.OperationalError, psycopg.InterfaceError)):
            raise AgentError("DATABASE_UNAVAILABLE", "БД недоступна.", retryable=True) from error
        raise AgentError("TEAM_UNAVAILABLE", "Не удалось загрузить команду.") from error

    deadline.remaining()
    for entry in teams.values():
        entry["members"] = list(entry["members"].values())
        entry["relationships"].sort(key=lambda link: link["type"])
    return list(teams.values())

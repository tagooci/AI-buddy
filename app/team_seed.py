from importlib.resources import files
from typing import Annotated, Literal, Self
from uuid import UUID

import click
from flask import current_app
from flask.cli import with_appcontext
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy import or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.extensions import db
from contracts.team import OnboardingAssignment, Person, Team, TeamMembership

SeedId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=64)]
RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DEMO_INTERN_ID = "alexander"


class SeedMember(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: SeedId
    name: RequiredText
    role: RequiredText
    grade: Annotated[str, StringConstraints(pattern=r"^E[1-8]$")] | None = None
    responsibilities: RequiredText | None = None


class SeedRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["mentor_of", "buddy_of", "manager_of"] = Field(alias="type")
    assignee_id: SeedId = Field(alias="from")
    intern_id: SeedId = Field(alias="to")


class TeamSeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: SeedId
    name: RequiredText
    members: list[SeedMember]
    relationships: list[SeedRelationship]

    @model_validator(mode="after")
    def validate_graph(self) -> Self:
        member_ids = {member.id for member in self.members}
        if len(member_ids) != len(self.members):
            raise ValueError("Member IDs must be unique.")
        if DEMO_INTERN_ID not in member_ids:
            raise ValueError(f"The demo team must include {DEMO_INTERN_ID}.")
        assignments = set()
        for link in self.relationships:
            if not {link.assignee_id, link.intern_id} <= member_ids:
                raise ValueError("Each relationship must reference two team members.")
            if link.assignee_id == link.intern_id:
                raise ValueError("A member cannot be assigned to themselves.")
            key = (link.intern_id, link.kind)
            if key in assignments:
                raise ValueError("An intern can have only one assignment of each type.")
            assignments.add(key)
        return self


def load_team_seed(seed: TeamSeed, user_id: UUID) -> None:
    with db.session.begin():
        team = insert(Team).values(id=seed.id, name=seed.name)
        db.session.execute(
            team.on_conflict_do_update(
                index_elements=["id"],
                set_={"name": team.excluded.name},
                where=Team.name.is_distinct_from(team.excluded.name),
            )
        )

        members = sorted(seed.members, key=lambda member: member.id)
        people = insert(Person).values(
            [{"id": member.id, "name": member.name, "grade": member.grade} for member in members]
        )
        db.session.execute(
            people.on_conflict_do_update(
                index_elements=["id"],
                set_={"name": people.excluded.name, "grade": people.excluded.grade},
                where=or_(
                    Person.name.is_distinct_from(people.excluded.name),
                    Person.grade.is_distinct_from(people.excluded.grade),
                ),
            )
        )
        db.session.execute(
            update(Person)
            .where(Person.id == DEMO_INTERN_ID, Person.user_id.is_distinct_from(user_id))
            .values(user_id=user_id)
        )

        memberships = insert(TeamMembership).values(
            [
                {
                    "team_id": seed.id,
                    "person_id": member.id,
                    "role": member.role,
                    "responsibilities": member.responsibilities,
                }
                for member in members
            ]
        )
        db.session.execute(
            memberships.on_conflict_do_update(
                index_elements=["team_id", "person_id"],
                set_={
                    "role": memberships.excluded.role,
                    "responsibilities": memberships.excluded.responsibilities,
                },
                where=or_(
                    TeamMembership.role.is_distinct_from(memberships.excluded.role),
                    TeamMembership.responsibilities.is_distinct_from(
                        memberships.excluded.responsibilities
                    ),
                ),
            )
        )

        if seed.relationships:
            assignments = insert(OnboardingAssignment).values(
                [{"team_id": seed.id, **link.model_dump()} for link in seed.relationships]
            )
            db.session.execute(
                assignments.on_conflict_do_update(
                    index_elements=["team_id", "intern_id", "kind"],
                    set_={"assignee_id": assignments.excluded.assignee_id},
                    where=OnboardingAssignment.assignee_id.is_distinct_from(
                        assignments.excluded.assignee_id
                    ),
                )
            )


def sync_team() -> TeamSeed:
    """Validate and synchronize the packaged demo team."""
    try:
        source = files("contracts").joinpath("seed", "team.json").read_text(encoding="utf-8")
        seed = TeamSeed.model_validate_json(source)
    except (OSError, UnicodeError, ValidationError) as error:
        raise RuntimeError(f"Could not read contracts/seed/team.json: {error}") from error

    try:
        load_team_seed(seed, UUID(current_app.config["TEST_USER_ID"]))
    except IntegrityError as error:
        raise RuntimeError(
            "The demo team conflicts with existing records. No changes were saved."
        ) from error
    except SQLAlchemyError as error:
        raise RuntimeError(
            "Could not save the demo team. Check the database connection and apply migrations."
        ) from error
    return seed


@click.command("seed-team")
@with_appcontext
def seed_team_command() -> None:
    """Load the demo team and link Alexander to TEST_USER_ID."""
    try:
        seed = sync_team()
    except RuntimeError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Loaded {seed.name}: {len(seed.members)} members.")

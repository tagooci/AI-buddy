from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, Text, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Person(Base):
    __tablename__ = "people"
    __table_args__ = (CheckConstraint("grade ~ '^E[1-8]$'", name="ck_people_engineering_grade"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    name: Mapped[str] = mapped_column(Text)
    work_contact: Mapped[str | None] = mapped_column(Text)
    grade: Mapped[str | None] = mapped_column(String(2))


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    channel_url: Mapped[str | None] = mapped_column(Text)


class TeamMembership(Base):
    __tablename__ = "team_memberships"

    team_id: Mapped[str] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    person_id: Mapped[str] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(Text)
    responsibilities: Mapped[str | None] = mapped_column(Text)


class OnboardingAssignment(Base):
    __tablename__ = "onboarding_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "intern_id"],
            ["team_memberships.team_id", "team_memberships.person_id"],
            name="fk_onboarding_assignments_intern_membership",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["team_id", "assignee_id"],
            ["team_memberships.team_id", "team_memberships.person_id"],
            name="fk_onboarding_assignments_assignee_membership",
            ondelete="CASCADE",
        ),
        CheckConstraint("intern_id <> assignee_id", name="ck_onboarding_assignments_distinct"),
        CheckConstraint(
            "kind IN ('mentor_of', 'buddy_of', 'manager_of')",
            name="ck_onboarding_assignments_kind",
        ),
        Index("ix_onboarding_assignments_team_assignee", "team_id", "assignee_id"),
    )

    team_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    intern_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    assignee_id: Mapped[str] = mapped_column(String(64))

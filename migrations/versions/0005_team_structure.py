"""Add people, teams, memberships and onboarding assignments.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "people",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), unique=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("work_contact", sa.Text()),
        sa.Column("grade", sa.String(2)),
        sa.CheckConstraint("grade ~ '^E[1-8]$'", name="ck_people_engineering_grade"),
    )
    op.create_table(
        "teams",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("channel_url", sa.Text()),
    )
    op.create_table(
        "team_memberships",
        sa.Column("team_id", sa.String(64), primary_key=True),
        sa.Column("person_id", sa.String(64), primary_key=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("responsibilities", sa.Text()),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_team_memberships_person_id", "team_memberships", ["person_id"])
    op.create_table(
        "onboarding_assignments",
        sa.Column("team_id", sa.String(64), primary_key=True),
        sa.Column("intern_id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("assignee_id", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id", "intern_id"],
            ["team_memberships.team_id", "team_memberships.person_id"],
            name="fk_onboarding_assignments_intern_membership",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id", "assignee_id"],
            ["team_memberships.team_id", "team_memberships.person_id"],
            name="fk_onboarding_assignments_assignee_membership",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("intern_id <> assignee_id", name="ck_onboarding_assignments_distinct"),
        sa.CheckConstraint(
            "kind IN ('mentor_of', 'buddy_of', 'manager_of')",
            name="ck_onboarding_assignments_kind",
        ),
    )
    op.create_index(
        "ix_onboarding_assignments_team_assignee",
        "onboarding_assignments",
        ["team_id", "assignee_id"],
    )


def downgrade():
    op.drop_table("onboarding_assignments")
    op.drop_table("team_memberships")
    op.drop_table("teams")
    op.drop_table("people")

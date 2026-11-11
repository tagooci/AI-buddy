"""Adaptation catalog and per-user progress.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Frozen initial catalog from the onboarding checklist; not imported from app code.
CATALOG = [
    (
        "organization",
        "Организационные моменты",
        "mentor",
        0,
        "1. Добавь стажёра во все необходимые чаты и каналы, в том числе в закрытые.\n"
        "2. Проверь, запросил ли стажёр доступы ко всем необходимым программам, инструментам и пространствам (Confluence, Jira и т. д.).\n"
        "3. Назначь со стажёром регулярные 1:1, на которых будешь рассказывать об особенностях работы в команде, инструментах, задачах и т. д.\n"
        "4. Обсуди цели и план на период адаптации, критерии успешного прохождения стажировки. Расскажи про целеполагание в команде и планы на ближайший период (OKR).",
    ),
    ("mentor-guide", "Запроси у куратора стажировки методичку наставника", "intern", 0, ""),
    ("meet-team", "Познакомься с командой, с которой будешь работать", "intern", 0, ""),
    (
        "work-with-mentor",
        "Работа с наставником",
        "intern",
        0,
        "1. Попроси добавить себя во все ключевые каналы и чаты.\n"
        "2. Обсуди с наставником встречи, на которых ты побывал(а), и задай возникшие вопросы.\n"
        "3. Заведи конспект, в котором будешь фиксировать информацию со встреч с наставником: общую информацию о компании, обратную связь по твоей работе и т. п.",
    ),
    (
        "team-space",
        "Запроси доступ в пространство своего кластера и/или команды и изучи его/их",
        "intern",
        0,
        "",
    ),
    (
        "internship-tracker",
        "Запроси у куратора инструмент для отслеживания прогресса стажёра. Внеси в него цели, задачи и ожидания",
        "intern",
        1,
        "",
    ),
    (
        "team-documents",
        "Изучи все необходимые документы и мануалы по работе в своей команде/вертикали/кластере, которыми с тобой поделился бадди/руководитель",
        "intern",
        1,
        "",
    ),
    (
        "data-protection",
        "Изучи основы защиты персональных данных и другие инструкции Авито",
        "intern",
        2,
        "1. Ознакомься с лендингом «Защита данных».\n"
        "2. Ознакомься с памяткой по раскрытию информации.\n"
        "3. Ознакомься с политикой по работе с КИ и её защите.",
    ),
    (
        "practice-guide",
        "Изучи памятку, как закрывать практику, писать учебные работы по Авито",
        "intern",
        3,
        "",
    ),
    (
        "equator-preparation",
        "Подготовься к экваторной встрече",
        "intern",
        4,
        "1. Сходи на мастер-классы для подготовки к экваторной встрече (приглашения будут в календаре).\n"
        "2. Для подготовки презентации можно посмотреть запись мастер-класса «Как и где создавать красивые презентации».\n"
        "3. Для подготовки речи выступления можно посмотреть онлайн-курс «Как оптимизировать коммуникацию, чтобы тебя все понимали».",
    ),
    (
        "equator-intern",
        "Экваторная встреча",
        "intern",
        4,
        "1. К выступлению на экваторе оформи презентацию по заданной структуре и подготовь речь.\n"
        "2. Согласуй презентацию с промежуточными результатами с куратором стажировки и бадди/руководителем.\n"
        "3. При необходимости попроси куратора стажировки или своего бадди/руководителя провести с тобой репетицию выступления.\n"
        "4. Обязательно сходи на экваторную встречу и представь свои промежуточные результаты.\n"
        "5. Прими участие во встрече с подведением итогов после экваторных встреч (приглашение будет в календаре).",
    ),
    (
        "mentor-feedback",
        "На 1:1 обсуди со стажёром промежуточные итоги стажировки, дай обратную связь по его прогрессу и результатам относительно целей",
        "mentor",
        4,
        "",
    ),
    (
        "equator-mentor",
        "Экваторная встреча",
        "mentor",
        4,
        "1. Сходи на бриф для бадди и руководителей перед экваторной встречей (приглашение будет в календаре).\n"
        "2. Проверь презентацию стажёра: в ней должны быть корректно отражены выполненные задачи и цели на стажировку.\n"
        "3. Если стажёр попросит провести репетицию выступления по презентации, поддержи его и назначь встречу на 15 минут.\n"
        "4. Подготовь напутственное слово для своего стажёра на экваторную встречу.\n"
        "5. Посети экваторную встречу своего стажёра (приглашение будет в календаре).",
    ),
    (
        "graduation",
        "Выпускной",
        "intern",
        4,
        "Приходи на выпускной! Все детали будут в приглашении в календаре. С вопросами можешь обратиться к своему куратору стажировки.",
    ),
]


def upgrade():
    op.create_table(
        "adaptation_tasks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("audience", sa.String(16), nullable=False),
        sa.Column("stage", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("audience IN ('intern', 'mentor')", name="ck_adaptation_tasks_audience"),
        sa.CheckConstraint("stage BETWEEN 0 AND 4", name="ck_adaptation_tasks_stage"),
    )
    op.create_table(
        "adaptation_profiles",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("audience", sa.String(16), nullable=False),
        sa.Column("started_on", sa.Date(), nullable=False),
        sa.Column("unlocked_stage", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint(
            "audience IN ('intern', 'mentor')", name="ck_adaptation_profiles_audience"
        ),
        sa.CheckConstraint("unlocked_stage BETWEEN 0 AND 4", name="ck_adaptation_profiles_stage"),
    )
    op.create_table(
        "adaptation_completions",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("adaptation_profiles.user_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "task_id",
            sa.String(64),
            sa.ForeignKey("adaptation_tasks.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "completed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    catalog = sa.table(
        "adaptation_tasks",
        sa.column("id", sa.String(64)),
        sa.column("title", sa.Text()),
        sa.column("description", sa.Text()),
        sa.column("audience", sa.String(16)),
        sa.column("stage", sa.Integer()),
        sa.column("position", sa.Integer()),
    )
    op.bulk_insert(
        catalog,
        [
            dict(
                id=id_,
                title=title,
                audience=audience,
                stage=stage,
                description=description,
                position=i,
            )
            for i, (id_, title, audience, stage, description) in enumerate(CATALOG)
        ],
    )


def downgrade():
    op.drop_table("adaptation_completions")
    op.drop_table("adaptation_profiles")
    op.drop_table("adaptation_tasks")

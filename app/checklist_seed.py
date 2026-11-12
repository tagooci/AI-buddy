from importlib.resources import files
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import AdaptationTask

CHECKLIST_FILE = "inter_checklist.json"


class ChecklistTask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=64)]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    description: str
    stage: int = Field(ge=0, le=4)
    position: int = Field(ge=0)


def sync_intern_checklist() -> None:
    """Add missing intern tasks and update changed fields while preserving progress."""
    try:
        source = files("contracts").joinpath("seed", CHECKLIST_FILE).read_bytes()
        tasks = TypeAdapter(list[ChecklistTask]).validate_json(source)
    except (OSError, ValidationError) as error:
        raise RuntimeError(f"Could not load contracts/seed/{CHECKLIST_FILE}: {error}") from error

    task_ids = {task.id for task in tasks}
    if not tasks or len(task_ids) != len(tasks):
        raise RuntimeError(f"{CHECKLIST_FILE} must contain tasks with unique IDs.")

    table = AdaptationTask.__table__
    rows = [
        {**task.model_dump(), "audience": "intern"}
        for task in sorted(tasks, key=lambda task: task.id)
    ]
    statement = insert(table).values(rows)
    fields = ("title", "description", "stage", "position")
    changes = {field: statement.excluded[field] for field in fields}
    with db.session.begin():
        db.session.execute(
            statement.on_conflict_do_update(
                index_elements=[table.c.id],
                set_=changes,
                where=(table.c.audience == "intern")
                & or_(
                    *(table.c[field].is_distinct_from(value) for field, value in changes.items())
                ),
            )
        )
        collision = db.session.scalar(
            select(table.c.id)
            .where(table.c.id.in_(sorted(task_ids)), table.c.audience != "intern")
            .limit(1)
        )
        if collision is not None:
            raise RuntimeError(f"{CHECKLIST_FILE} uses another checklist's task ID: {collision}")

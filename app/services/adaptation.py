from calendar import monthrange
from datetime import UTC, date, timedelta
from typing import Any
from uuid import UUID

from flask import current_app
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.errors import ApiError
from app.extensions import db
from app.models import AdaptationCompletion, AdaptationProfile, AdaptationTask, utc_now

STAGE_LABELS = ("1-я неделя", "2-я неделя", "1-й месяц", "2-й месяц", "После 3-х месяцев")


def add_months(start: date, months: int) -> date:
    month_index = start.year * 12 + start.month - 1 + months
    year, month = divmod(month_index, 12)
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def scheduled_stage(start: date, today: date) -> int:
    starts = (
        start,
        start + timedelta(days=7),
        start + timedelta(days=14),
        add_months(start, 1),
        add_months(start, 3),
    )
    return max((i for i, day in enumerate(starts) if day <= today), default=0)


def _load(
    user_id: UUID, track: str = "adaptation"
) -> tuple[AdaptationProfile, list[AdaptationTask], dict]:
    if track not in {"adaptation", "backend"}:
        raise ApiError("INVALID_REQUEST", "Неизвестный чек-лист.", 400)
    start = current_app.config.get("ADAPTATION_START_DATE") or utc_now().date()
    db.session.execute(
        insert(AdaptationProfile)
        .values(
            user_id=user_id,
            audience=current_app.config["TEST_USER_ROLE"],
            started_on=start,
            unlocked_stage=0,
        )
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    # Serialize reads and writes for a user, including concurrent first requests.
    profile = db.session.scalar(
        select(AdaptationProfile).where(AdaptationProfile.user_id == user_id).with_for_update()
    )
    tasks = list(
        db.session.scalars(
            select(AdaptationTask)
            .where(AdaptationTask.audience == profile.audience, AdaptationTask.track == track)
            .order_by(AdaptationTask.position, AdaptationTask.id)
        )
    )
    if not tasks:
        raise ApiError("CHECKLIST_NOT_CONFIGURED", "Каталог адаптации пока не загружен.", 503, True)
    completions = {
        row.task_id: row
        for row in db.session.scalars(
            select(AdaptationCompletion).where(AdaptationCompletion.user_id == user_id)
        )
    }
    return profile, tasks, completions


def _serialize(profile: AdaptationProfile, tasks: list[AdaptationTask], completions: dict) -> dict:
    labels = (
        STAGE_LABELS
        if tasks[0].track == "adaptation"
        else (
            "1-я неделя",
            "2-я неделя",
            "1-й месяц",
            "2-й месяц",
            "3-й месяц",
            "После 3-х месяцев",
        )
    )

    def item(task: AdaptationTask) -> dict:
        completion = completions.get(task.id)
        return {
            "id": task.id,
            "title": task.title,
            "description": task.description,
            "stage": task.stage,
            "stage_label": labels[task.stage],
            "completed": completion is not None,
            "completed_at": (
                completion.completed_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
                if completion
                else None
            ),
        }

    stage = scheduled_stage(profile.started_on, utc_now().date())
    if tasks[0].track == "backend":
        start = profile.started_on
        starts = (
            start,
            start + timedelta(days=7),
            start + timedelta(days=14),
            add_months(start, 1),
            add_months(start, 2),
            add_months(start, 3),
        )
        stage = max((i for i, day in enumerate(starts) if day <= utc_now().date()), default=0)
    total = len(tasks)
    completed = sum(task.id in completions for task in tasks)
    return {
        "started_on": profile.started_on.isoformat(),
        "audience": profile.audience,
        "current_stage": stage,
        "current_stage_label": labels[stage],
        "progress": {
            "completed": completed,
            "total": total,
            "percent": round(completed * 100 / total),
        },
        "items": [item(task) for task in tasks],
        "history": [],
    }


def get_checklist(user_id: UUID, track: str = "adaptation") -> dict[str, Any]:
    try:
        profile, tasks, completions = _load(user_id, track)
        result = _serialize(profile, tasks, completions)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise


def update_checklist(
    user_id: UUID,
    task_id: str,
    completed: bool,
    expected_completed: bool | None = None,
    track: str = "adaptation",
) -> dict[str, Any]:
    try:
        profile, tasks, completions = _load(user_id, track)
        task = next((task for task in tasks if task.id == task_id), None)
        if task is None:
            raise ApiError("CHECKLIST_TASK_NOT_FOUND", "Пункт чек-листа не найден.", 404)
        if expected_completed is not None and (task_id in completions) != expected_completed:
            raise ApiError(
                "CHECKLIST_CONFLICT", "Пункт изменён в другой вкладке. Обновите список.", 409
            )
        if completed and task_id not in completions:
            completion = AdaptationCompletion(
                user_id=user_id, task_id=task_id, completed_at=utc_now()
            )
            db.session.add(completion)
            completions[task_id] = completion
        elif not completed and task_id in completions:
            db.session.delete(completions.pop(task_id))
        result = _serialize(profile, tasks, completions)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise


def archive_checklist_tasks(user_id: UUID, task_ids: list[str]) -> dict[str, Any]:
    try:
        profile, tasks, completions = _load(user_id)
        available = {task.id for task in tasks}
        for task_id in task_ids:
            if task_id not in available:
                raise ApiError("CHECKLIST_TASK_NOT_FOUND", "Пункт чек-листа не найден.", 404)
            if task_id not in completions:
                raise ApiError(
                    "CHECKLIST_TASK_NOT_COMPLETED",
                    "В историю можно перенести только выполненные пункты.",
                    409,
                )
        # Compatibility endpoint: old clients cannot hide tasks globally.
        result = _serialize(profile, tasks, completions)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise

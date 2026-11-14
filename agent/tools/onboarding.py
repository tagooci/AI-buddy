"""Read the authenticated user's persisted checklist without creating or modifying it."""

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError

from agent.schemas import AgentError
from app.models import AdaptationCompletion, AdaptationProfile, AdaptationTask


def get_my_onboarding(user_id, *, session_factory, deadline):
    if user_id is None:
        raise AgentError("USER_CONTEXT_REQUIRED", "Не определён пользователь для чтения адаптации.")
    try:
        with session_factory() as session:
            session.execute(select(func.set_config(
                "statement_timeout", str(max(1, int(deadline.remaining(10) * 1000))), True,
            )))
            profile = session.get(AdaptationProfile, user_id)
            if profile is None:
                return {"configured": False, "items": [], "reason": "План ещё не открыт пользователем."}
            rows = session.execute(
                select(AdaptationTask, AdaptationCompletion.completed_at)
                .outerjoin(AdaptationCompletion, and_(
                    AdaptationCompletion.task_id == AdaptationTask.id,
                    AdaptationCompletion.user_id == user_id,
                ))
                .where(AdaptationTask.audience == profile.audience)
                .order_by(AdaptationTask.track, AdaptationTask.stage,
                          AdaptationTask.position, AdaptationTask.id)
            ).all()
            items = [{
                "id": task.id, "track": task.track, "stage": task.stage,
                "title": task.title, "completed": completed_at is not None,
                "completed_at": completed_at.isoformat() if completed_at else None,
            } for task, completed_at in rows]
            result = {
                "configured": True, "started_on": profile.started_on.isoformat(),
                "total": len(items), "completed": sum(i["completed"] for i in items),
                "items": items,
                "limitations": "Невыполненный пункт сам по себе не означает блокер или просрочку.",
            }
    except SQLAlchemyError as error:
        raise AgentError("ONBOARDING_UNAVAILABLE", "Не удалось прочитать прогресс адаптации.",
                         retryable=True) from error
    deadline.remaining()
    return result

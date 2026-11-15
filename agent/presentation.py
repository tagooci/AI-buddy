"""Render factual lists from validated tool records without a generative round trip."""

from agent.schemas import AgentAnswer, AgentSource


def render_list(intent, records, action=None):
    if intent == "onboarding":
        data = records[0]["data"]
        if not data["configured"]:
            return AgentAnswer(content="Ваш персональный план адаптации ещё не открыт.",
                               status="insufficient_context", sources=[], basis="tools")
        lines = [f"В плане выполнено {data['completed']} из {data['total']} пунктов.", ""]
        for item in data["items"]:
            mark = "выполнено" if item["completed"] else "ещё не выполнено"
            lines.append(f"- {item['title']} ({item['track']}) — {mark}.")
        return AgentAnswer(content="\n".join(lines), status="answered", sources=[], basis="tools")
    if intent == "team":
        teams = [t for r in records for t in r.get("data", {}).get("teams", [])]
        blocks = []
        for team in teams:
            lines = [f"**Команда «{team['name']}»**", ""]
            lines.extend(
                f"- {m['name']} — {m.get('role', 'участник команды')}" for m in team["members"]
            )
            blocks.append("\n".join(lines))
        return AgentAnswer(
            content="\n\n".join(blocks) or "У вас пока нет привязанной команды.",
            status="answered",
            sources=[],
            basis="tools",
        )
    if intent == "jira" and action in {"my_tasks", "board_tasks"}:
        items = [r for r in records if r.get("kind") == "jira_task"]
        page = next((r["data"] for r in records if r.get("id") == "J1"), {})
        title = "Ваши задачи" if action == "my_tasks" else "Задачи доски"
        lines = [f"**{title}**", ""]
        for r in items:
            item = r["data"]
            lines.append(
                f"- **{item['key']}** — {item['summary']} · {item.get('status') or 'статус не указан'}"
            )
        if not items:
            lines.append("По выбранным условиям задач не найдено.")
        if page.get("has_more"):
            lines.extend(["", "Показана часть результатов; есть ещё задачи."])
        return AgentAnswer(
            content="\n".join(lines),
            status="answered",
            basis="tools",
            sources=[AgentSource(**r["source"]) for r in items if "source" in r],
        )
    return None


def unavailable_text(intent):
    subject = {
        "team": "состав команды",
        "onboarding": "прогресс адаптации",
        "jira": "данные о задачах",
        "github": "данные о pull request",
        "leave": "данные о заявках",
        "documents": "сведения из базы знаний",
    }.get(intent, "эту часть ответа")
    return f"Сейчас не удалось получить {subject}. Попробуйте запросить их ещё раз."

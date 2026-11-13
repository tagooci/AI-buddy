"""Own-request search, refusal evidence, and conservative POST reconciliation."""

from datetime import UTC, datetime, timedelta

from agent.leave_presentation import display_date
from agent.schemas import AgentAnswer


def answer(text, rows=(), draft_id=None):
    from agent.leave_flow import source

    return AgentAnswer(
        content=text,
        status="answered",
        sources=[source(r) for r in rows],
        basis="tools",
        leave_draft_id=draft_id,
    )


def recover_row(agent, tools, row):
    # JSM has no idempotency-key field. A similar request is evidence, not a
    # provable correlation: never automatically retry POST or claim certainty.
    if not row.get("sending_at"):
        return answer(
            "У старой операции неизвестно время отправки. Проверьте Jira вручную; повторная отправка заблокирована."
        )
    since = row["sending_at"]
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    matches = []
    p, c = row["payload"], tools.config
    for item in tools.all_my_leave_requests():
        if not item.created_at or datetime.fromisoformat(item.created_at) < since - timedelta(
            seconds=5
        ):
            continue
        f = item.fields
        try:
            same = (
                item.summary.strip() == p["summary"].strip()
                and f[c.kind_field]["id"] == p["kind_id"]
                and datetime.fromisoformat(f[c.start_field])
                == datetime.fromisoformat(p["starts_at"])
                and datetime.fromisoformat(f[c.end_field]) == datetime.fromisoformat(p["ends_at"])
                and {u["accountId"] for u in f[c.manager_field]} == {c.manager_account_id}
            )
        except (KeyError, TypeError, ValueError):
            same = False
        if same:
            matches.append(item)
    if matches:
        return answer(
            "В Jira найдены заявки с теми же данными после начала отправки:\n\n"
            + "\n".join(f"- **{r.key}** — {r.status}." for r in matches)
            + "\n\nЭто возможный результат отправки. Проверьте заявку по ссылке. Повторная отправка заблокирована, чтобы не создать дубль.",
            matches,
        )
    return answer(
        "После начала отправки совпадающая заявка пока не найдена в Jira. "
        "Результат остаётся неизвестным: поиск может обновиться с задержкой. "
        "Повторите «Проверь отправку заявки» позднее. Автоматически повторно не отправляю."
    )


def query_leave(agent, tools, request, deadline):
    if request.action == "recover":
        rows = agent.leave_store.uncertain(agent.user_id) if agent.leave_store else []
        if not rows:
            return answer("Операций с неизвестным результатом отправки нет.")
        # Report every unresolved operation, not just whichever ticket was in chat.
        results = []
        for row in rows[:20]:
            deadline.remaining()
            results.append(recover_row(agent, tools, row))
        sources = [s for r in results for s in r.sources]
        return AgentAnswer(
            content="\n\n".join(r.content for r in results)
            + ("\n\nПроверены первые 20 операций." if len(rows) > 20 else ""),
            status="answered",
            sources=sources,
            basis="tools",
        )
    if request.action in {"latest", "refusal", "revise_refused"}:
        if request.issue_key:
            row = next(
                (
                    r
                    for r in tools.all_my_leave_requests()
                    if r.key.casefold() == request.issue_key.casefold()
                ),
                None,
            )
            if row is None:
                from agent.clients.jira import JiraError

                raise JiraError("JIRA_FORBIDDEN", "Заявка не найдена среди ваших заявок.")
        else:
            candidates = tools.search_my_leave_requests(
                status=request.status_filter,
                kind=request.kind_filter,
                text=request.search_text,
                date_from=request.date_from,
                date_to=request.date_to,
                date_field=request.date_field,
            )
            row = candidates[0] if candidates else None
        if row is None:
            return answer("В Jira нет ваших заявок по заданным условиям.")
        if request.action == "latest":
            return answer(
                f"Последняя созданная заявка — **{row.key}: {row.summary}**.\n"
                f"Создана: {display_date(row.created_at)}. Статус: **{row.status}**.",
                [row],
            )
        if tools.approval_decision(row.key) != "declined":
            return answer(
                f"У заявки **{row.key}** сейчас нет актуального отказа согласующего. Статус: {row.status}.",
                [row],
            )
        comments = tools.refusal_comments(row.key)
        if request.action == "revise_refused":
            c, f = tools.config, row.fields
            payload = dict(
                summary=row.summary,
                kind_id=f[c.kind_field]["id"],
                starts_at=f[c.start_field],
                ends_at=f[c.end_field],
            )
            from agent.leave_store import binding

            draft = agent.leave_store.draft(
                agent.user_id, agent.operation_id, payload, binding(tools)
            )
            if draft["state"] == "deleted":
                return answer(
                    "Этот черновик уже удалён. Подготовьте новую исправленную заявку отдельным сообщением."
                )
            return answer(
                f"Создан отдельный черновик на основе отклонённой заявки **{row.key}**. "
                "Исходная заявка не изменена. Нажмите «Изменить заявку», внесите исправления "
                "и подтвердите отправку новой заявки.",
                [row],
                draft["id"],
            )
        text = f"Заявка **{row.key}** отклонена.\n\n"
        if comments:
            text += "Публичные комментарии согласующего после начала этого согласования:\n\n"
            text += "\n\n".join(f"{c.author or 'Согласующий'}:\n{c.text}" for c in comments)
            text += "\n\nЭти комментарии приведены дословно; отдельного структурированного поля причины отказа Jira не возвращает."
        else:
            text += "Публичных комментариев отклонившего согласующего в этом согласовании нет. Причину отказа определить не могу."
        return answer(
            text + "\n\nМожно попросить «Подготовь исправленную заявку на основе " + row.key + "».",
            [row],
        )
    rows = tools.search_my_leave_requests(
        status=request.status_filter,
        kind=request.kind_filter,
        text=request.search_text,
        date_from=request.date_from,
        date_to=request.date_to,
        date_field=request.date_field,
    )
    if request.action == "count":
        return answer(
            f"Найдено ваших заявок на отсутствие в Jira: **{len(rows)}**. Неотправленные черновики не учитываются."
        )
    page = rows[request.start_at : request.start_at + request.limit]
    text = "Найдено заявок: **" + str(len(rows)) + "**.\n\n"
    text += (
        "\n".join(f"- **{r.key}** — {r.summary}. Статус: {r.status}." for r in page)
        or "По заданным фильтрам заявок нет."
    )
    if request.start_at + len(page) < len(rows):
        text += (
            "\n\nЕсть следующая страница. Для продолжения укажите смещение "
            + str(request.start_at + len(page))
            + "."
        )
    return answer(text, page)

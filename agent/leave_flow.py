"""Graph branch for leave reads, durable drafts and explicit submission."""

import hashlib
import json

from agent.clients.jira import JiraError
from agent.leave_presentation import display_date
from agent.leave_store import binding
from agent.schemas import AgentAnswer, AgentError, AgentSource
from agent.tools.jira_leave import JiraLeaveTools, LeaveConfig


def leave_tools(agent, deadline):
    if agent.user_id is None or agent.jira_factory is None:
        raise AgentError("JIRA_FORBIDDEN", "Jira не привязана к этому пользователю.")
    # Reuse the same server-side user binding and per-request deadline as task tools.
    task_tools = agent.jira_factory(deadline)
    return JiraLeaveTools(task_tools.client, LeaveConfig.from_env())


def clarification(text, draft_id=None):
    return AgentAnswer(
        content=text,
        status="needs_clarification",
        sources=[],
        basis="tools",
        leave_draft_id=draft_id,
    )


def source(result):
    text = result.model_dump_json()
    return AgentSource(
        title=f"{result.key}: {result.summary}",
        document_path=f"jira/{result.key}",
        section="Jira",
        url=result.url,
        version=hashlib.sha256(text.encode()).hexdigest(),
        quote=text,
    )


def run_leave(agent, request, deadline):
    try:
        return _run_leave(agent, request, deadline)
    except JiraError as error:
        if request.action in {"draft", "confirm"} and error.code == "JIRA_INVALID_REQUEST":
            return clarification(error.message)
        raise AgentError(error.code, error.message, retryable=error.retryable) from error


def leave_type_choices(agent, deadline):
    try:
        tools = leave_tools(agent, deadline)
        return next(f.options for f in tools.get_leave_fields() if f.id == tools.config.kind_field)
    except JiraError as error:
        raise AgentError(error.code, error.message, retryable=error.retryable) from error


def _run_leave(agent, request, deadline):
    deadline.remaining()
    action = request.action
    if action == "resume_draft":
        if agent.user_id is None or agent.leave_store is None:
            raise AgentError("USER_CONTEXT_REQUIRED", "Не определён пользователь.")
        row = agent.leave_store.resume_latest(agent.user_id)
        if row is None:
            return clarification("Сохранённых черновиков нет. Можем создать новую заявку.")
        if row["state"] == "collecting":
            return _run_leave(agent, request.model_copy(update={"action": "draft"}), deadline)
        p = row["payload"]
        options = leave_type_choices(agent, deadline)
        label = next(
            (o.label for o in options if o.id == p["kind_id"]),
            "Выберите актуальный вид в редакторе",
        )
        return AgentAnswer(
            content=f"**Продолжим заполнение заявки**\n\n- Название: {p['summary']}\n- Вид: {label}\n"
            f"- Начало: {display_date(p['starts_at'])}\n- Окончание: {display_date(p['ends_at'])}\n\n"
            "Нажмите «Изменить заявку», чтобы поправить данные, или подтвердите отправку.",
            status="needs_clarification",
            sources=[],
            basis="tools",
            leave_draft_id=row["id"],
        )
    if action in {"drafts", "delete_drafts"}:
        if agent.user_id is None or agent.leave_store is None:
            raise AgentError("USER_CONTEXT_REQUIRED", "Не определён пользователь для черновиков.")
        if action == "delete_drafts":
            if agent.operation_id is None:
                raise AgentError("JIRA_CONFIGURATION_ERROR", "Не задан идентификатор операции.")
            count = agent.leave_store.delete_all(agent.user_id, agent.operation_id)
            text = (
                f"Удалено черновиков: {count}. Отправленные заявки Jira не затронуты."
                if count
                else "Неотправленных черновиков для удаления нет."
            )
            return AgentAnswer(content=text, status="answered", sources=[], basis="tools")
        return AgentAnswer(
            content="Могу удалить сохранённые черновики, в том числе отменённые. "
            "Выберите черновик кнопкой «Удалить» или напишите «Удали все черновики». "
            "Отправленные заявки Jira не затрагиваются.",
            status="answered",
            sources=[],
            basis="tools",
            show_leave_drafts=True,
        )
    tools = leave_tools(agent, deadline)
    if action in {"confirm", "cancel"}:
        # Confirmation IDs are set by deterministic parsing of the current question,
        # never by the query model or history.
        store = agent.leave_store
        if store is None:
            raise AgentError("JIRA_CONFIGURATION_ERROR", "Хранилище заявок не настроено.")
        row = store.load(agent.user_id, request.confirmation_id)
        if row["state"] == "deleted":
            return AgentAnswer(
                content="Этот черновик удалён. Для отправки подготовьте новую заявку.",
                status="answered",
                sources=[],
                basis="tools",
            )
        if action == "cancel":
            row = store.cancel(agent.user_id, row["id"])
            text = (
                "Заявка отменена и не отправлена в Jira."
                if row["state"] == "cancelled"
                else "Отправка заявки уже началась. Отменить этот черновик нельзя; проверьте Jira."
            )
            return AgentAnswer(content=text, status="answered", sources=[], basis="tools")
        if row["state"] == "cancelled":
            return AgentAnswer(
                content="Эта заявка отменена. Для отправки подготовьте новую.",
                status="answered",
                sources=[],
                basis="tools",
            )
        if row["state"] == "succeeded":
            from agent.tools.jira_leave import LeaveRequest

            result = LeaveRequest(**row["result"])
            return AgentAnswer(
                content=f"Заявка уже отправлена: {result.key}.",
                status="answered",
                sources=[source(result)],
                basis="tools",
            )
        if row["binding"] != binding(tools):
            return clarification(
                "Настройки Jira или руководитель изменились. Подготовьте заявку заново."
            )
        if row["state"] == "sending":
            from agent.leave_queries import recover_row

            return recover_row(agent, tools, row)
        # Validate BEFORE claiming, so correctable input/provider errors do not consume a draft.
        if row["state"] == "draft":
            tools.validate_leave_request(**row["payload"])
            deadline.remaining()
        if not store.claim(agent.user_id, row["id"]):
            latest = store.load(agent.user_id, row["id"])
            if latest["state"] in {"deleted", "cancelled"}:
                return AgentAnswer(
                    content="Черновик удалён или отменён. Заявка не отправлена.",
                    status="answered",
                    sources=[],
                    basis="tools",
                )
            return clarification(
                "Отправка этой заявки уже началась, но результат пока неизвестен. "
                "Проверьте Jira перед созданием другой заявки."
            )
        try:
            row = store.load(agent.user_id, row["id"])
            result = tools.create_leave_request(**row["payload"])
            store.finish(agent.user_id, row["id"], result.model_dump(mode="json"))
        except Exception as error:
            if isinstance(error, JiraError) and error.status_code in {400, 401, 403, 404, 429}:
                store.rejected(agent.user_id, row["id"])
                return clarification(
                    "Jira отклонила отправку: "
                    + error.message
                    + " Черновик сохранён. После устранения причины можно подтвердить снова.",
                    row["id"],
                )
            # The durable sending marker also covers process crashes and checkpoint failures.
            from agent.leave_queries import recover_row

            try:
                return recover_row(agent, tools, store.load(agent.user_id, row["id"]))
            except Exception:
                raise AgentError(
                    "JIRA_CREATE_OUTCOME_UNKNOWN",
                    "Результат отправки неизвестен. Можно попросить «Проверь отправку заявки». Повторно не отправляю.",
                ) from error
        return AgentAnswer(
            content=f"Заявка {result.key} отправлена. Статус: {result.status}.",
            status="answered",
            sources=[source(result)],
            basis="tools",
        )
    if action == "draft":
        if agent.leave_store is None or agent.operation_id is None:
            raise AgentError("JIRA_CONFIGURATION_ERROR", "Хранилище черновиков не настроено.")
        snapshot = agent.leave_store.collect(
            agent.user_id,
            agent.operation_id,
            {k: getattr(request, k) for k in ("summary", "kind", "starts_at", "ends_at")},
            binding(tools),
            fresh=request.fresh,
        )
        values = snapshot["payload"]
        request = request.model_copy(
            update={k: values.get(k, "") for k in ("summary", "kind", "starts_at", "ends_at")}
        )
        missing = [
            label
            for name, label in [
                ("summary", "название"),
                ("kind", "вид отсутствия"),
                ("starts_at", "дату и время начала"),
                ("ends_at", "дату и время окончания"),
            ]
            if not getattr(request, name).strip()
        ]
        if missing:
            text = "Для заявки на отсутствие укажите: " + ", ".join(missing) + "."
            if not request.kind.strip():
                text += "\n\nДоступные виды отсутствия:\n" + "\n".join(
                    "- " + o.label for o in leave_type_choices(agent, deadline)
                )
            return clarification(text, snapshot["id"])
        fields = tools.get_leave_fields()
        options = next((f.options for f in fields if f.id == tools.config.kind_field), None)
        if options is None:
            raise AgentError("JIRA_CONFIGURATION_ERROR", "Поле вида отсутствия не найдено.")
        option = next(
            (
                o
                for o in options
                if request.kind.strip().casefold() in {o.id.casefold(), o.label.casefold()}
            ),
            None,
        )
        if option is None:
            return clarification(
                "Выберите вид отсутствия из формы Jira: "
                + "\n"
                + "\n".join("- " + o.label for o in options),
                snapshot["id"],
            )
        payload = dict(
            summary=request.summary,
            kind_id=option.id,
            starts_at=request.starts_at,
            ends_at=request.ends_at,
        )
        tools.validate_leave_request(**payload)
        if agent.leave_store is None or agent.operation_id is None:
            raise AgentError("JIRA_CONFIGURATION_ERROR", "Хранилище заявок не настроено.")
        row = agent.leave_store.finalize(agent.user_id, snapshot, payload)
        if row["state"] == "deleted":
            return AgentAnswer(
                content="Этот черновик был удалён. Начните новую заявку.",
                status="answered",
                sources=[],
                basis="tools",
            )
        if row["binding"] != binding(tools):
            return clarification(
                "Настройки заявки на отсутствие изменились. Подготовьте новую заявку."
            )
        p = row["payload"]
        # Display persisted values, including after a resumed/retried draft node.
        label = next((o.label for o in options if o.id == p["kind_id"]), p["kind_id"])
        manager = tools.client._request(
            "/rest/api/3/user", params={"accountId": tools.config.manager_account_id}
        ).get("displayName", "Настроенный руководитель")
        return clarification(
            f"**Заявка на отсутствие**\n\n- Название: {p['summary']}\n- Вид: {label}\n"
            f"- Начало: {display_date(p['starts_at'])}\n"
            f"- Окончание: {display_date(p['ends_at'])}\n"
            f"- Согласующий: {manager}\n\nВремя — по часовому поясу заявки.\n\nПроверьте данные и подтвердите отправку.",
            row["id"],
        )
    if action in {"latest", "search", "count", "refusal", "revise_refused", "recover"}:
        from agent.leave_queries import query_leave

        return query_leave(agent, tools, request, deadline)
    if action == "count":
        result = tools.count_my_leave_requests()
        return AgentAnswer(
            content=f"В Jira у вас заявок на отгул или отпуск: **{result.total}**. "
            "Учтены все статусы, включая завершённые. Неотправленные черновики не учитываются.",
            status="answered",
            sources=[],
            basis="tools",
        )
    result_source = None
    if action == "my_requests":
        from agent.leave_queries import query_leave

        return query_leave(agent, tools, request.model_copy(update={"action": "search"}), deadline)
    elif action == "fields":
        options = leave_type_choices(agent, deadline)
        return AgentAnswer(
            content="Доступные виды отсутствия:\n\n" + "\n".join("- " + o.label for o in options),
            status="answered",
            sources=[],
            basis="tools",
        )
    else:
        if not request.issue_key:
            return clarification("Укажите ключ заявки, например BQES-2.")
        if action == "request":
            result = tools.get_leave_request(request.issue_key)
            result_source = source(result)
        elif action == "approvals":
            result = tools.get_leave_approvals(
                request.issue_key, start=request.start_at, limit=request.limit
            )
        elif action == "comments":
            result = tools.get_leave_comments(
                request.issue_key, start=request.start_at, limit=request.limit
            )
        else:
            raise AgentError("INVALID_REQUEST", "Неизвестное действие с заявкой.")
        data = result.model_dump(mode="json")
    if len(json.dumps(data, ensure_ascii=False)) > agent.config.context_max_chars:
        raise AgentError("TOOL_RESULT_TOO_LARGE", "Результат слишком большой. Уточните запрос.")
    record = {"id": "J1", "kind": "jira_leave", "data": data}
    if result_source is not None:
        record["source"] = result_source.model_dump()
    return [record]

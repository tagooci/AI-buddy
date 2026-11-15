"""Bounded conversation context and optional standalone-question rewriting."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agent.clients.jira import JiraError
from agent.clients.llm import LLMClient
from agent.config import AgentConfig
from agent.prompts import LEAVE_QUERY_PROMPT as QUERY_PROMPT
from agent.schemas import AgentError, Deadline, HistoryMessage, LeaveRequest, PreparedQuery

# Explicit requests to take leave; questions about policy still use normal routing.
LEAVE_START = re.compile(
    r"^(?:я\s+)?хочу\s+(?:взять|оформить|подать)\s+"
    r"(?:(?:заявку\s+на)\s+)?"
    r"(?:(?:учебный|ежегодный|оплачиваемый|неоплачиваемый)\s+)?"
    r"(?:отгул|отпуск|отсутствие)\b",
    re.I,
)
LEAVE_KIND_REPLY = re.compile(
    r"(?:учебный отпуск|ежегодный оплачиваемый отпуск|отпуск за свой сч[её]т"
    r"(?: \(без сохранения зарплаты\))?|отгул за работу в выходной или праздник|"
    r"время отдыха за сверхурочную работу|донорский день отдыха)[.!]?",
    re.I,
)


def is_leave_start(question: str) -> bool:
    return bool(LEAVE_START.match(question.strip()))


def leave_kind_reply(question: str) -> str | None:
    text = question.strip()
    return text.rstrip(".!") if LEAVE_KIND_REPLY.fullmatch(text) else None


LEAVE_TIME_RANGE = re.compile(
    r"(?P<day>[0-9]{1,2})\s+(?P<month>[а-яё]+)(?:\s+(?P<year>[0-9]{4})(?:\s+года?)?)?"
    r"\s+с\s+(?P<start>[0-9]{1,2}(?::[0-9]{2})?)(?:\s+(?P<start_part>утра|дня|вечера|ночи))?"
    r"\s+до\s+(?P<end>[0-9]{1,2}(?::[0-9]{2})?)(?:\s+(?P<end_part>утра|дня|вечера|ночи))?"
    r"(?:\s+(?P<moscow>по московскому времени|мск))?[.!]?",
    re.I,
)
MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def _leave_time(value, part):
    hour, _, minute = value.partition(":")
    hour = int(hour)
    if part and 1 <= hour <= 12:
        hour = hour % 12 + (12 if part.lower() in {"дня", "вечера"} else 0)
    return hour, int(minute or "0")


def _prepare_time_range(question, match, leave_profile):
    def clarify(message):
        return PreparedQuery(
            query=question,
            intent="leave",
            needs_clarification=True,
            clarification=message,
        )

    try:
        zone_name = (
            "Europe/Moscow"
            if match["moscow"]
            else (leave_profile() or {}).get("timeZone")
            if leave_profile
            else None
        )
        zone = ZoneInfo(zone_name) if zone_name else None
    except (JiraError, ZoneInfoNotFoundError, ValueError, TypeError):
        zone = None
    if zone is None:
        return clarify("Укажите часовой пояс для этого периода, например «по московскому времени».")

    today = datetime.now(zone).date()
    try:
        year = int(match["year"]) if match["year"] else today.year
        month = MONTHS.index(match["month"].lower()) + 1
        day = int(match["day"])
        start = datetime(
            year, month, day, *_leave_time(match["start"], match["start_part"]), tzinfo=zone
        )
        end = datetime(year, month, day, *_leave_time(match["end"], match["end_part"]), tzinfo=zone)
    except ValueError:
        return clarify("Проверьте дату и время начала и окончания отсутствия.")
    if not match["year"] and start.date() < today:
        return clarify("Эта дата в текущем году уже прошла. Укажите год отсутствия.")
    if end <= start:
        return clarify("Время окончания должно быть позже начала. Уточните период отсутствия.")
    return PreparedQuery(
        query=question,
        intent="leave",
        leave=LeaveRequest(
            action="draft",
            starts_at=start.isoformat(),
            ends_at=end.isoformat(),
        ),
    )


def select_history(
    history: list[HistoryMessage],
    config: AgentConfig,
) -> list[HistoryMessage]:
    selected: list[HistoryMessage] = []
    remaining = config.history_max_chars
    for raw in reversed(history[-config.history_limit :]):
        item = HistoryMessage.model_validate(raw)
        if len(item.content) > remaining:
            continue
        selected.append(item)
        remaining -= len(item.content)
    return list(reversed(selected))


def prepare_leave(
    question: str,
    history: list[HistoryMessage],
    llm: LLMClient,
    config: AgentConfig,
    deadline: Deadline,
    leave_profile=None,
    leave_session=None,
) -> PreparedQuery:
    if not isinstance(question, str) or not question.strip():
        raise AgentError("INVALID_REQUEST", "Вопрос не должен быть пустым.")
    if len(question) > config.query_max_chars or "\x00" in question:
        raise AgentError(
            "INVALID_REQUEST", "Вопрос слишком длинный или содержит недопустимые символы."
        )
    try:
        question.encode("utf-8")
    except UnicodeError as error:
        raise AgentError("INVALID_REQUEST", "Некорректная кодировка вопроса.") from error
    question = question.strip()
    if re.search(r"продолж|возобнов|верни.*черновик", question, re.I) and re.search(
        r"черновик|заявк|отгул|отпуск",
        " ".join([question, *(h.content for h in history[-4:])]),
        re.I,
    ):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="resume_draft")
        )
    delete_all = re.fullmatch(
        r"(?:пожалуйста[, ]+)?(?:удали|удалить|очисти)\s+все\s+(?:мои\s+)?черновики"
        r"(?:\s+заявок)?(?:\s+на\s+(?:отгул|отпуск))?[.!]?",
        question,
        re.I,
    )
    if delete_all:
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="delete_drafts")
        )
    if re.search(r"черновик", question, re.I):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="drafts")
        )
    confirmation = re.fullmatch(
        r"(отправить|отменить) заявку ([a-f0-9]{32})[.!]?", question.casefold()
    )
    if confirmation:
        return PreparedQuery(
            query=question,
            intent="leave",
            leave=LeaveRequest(
                action="confirm" if confirmation.group(1) == "отправить" else "cancel",
                confirmation_id=confirmation.group(2),
            ),
        )
    # Common recall requests have an unambiguous route even with rewriting disabled.
    if re.fullmatch(
        r"(?:что я (?:спрашивал[аи]?|писал[аи]?)(?: (?:ранее|раньше|до этого))?"
        r"|о ч[её]м мы (?:говорили|общались|переписывались)"
        r"|что мы обсуждали)(?:[?!.]*)",
        question.casefold(),
    ):
        return PreparedQuery(query=question[:2000], intent="conversation")
    if re.fullmatch(
        r"(?:какая у меня команда|кто (?:в моей команде|мой наставник|мой тимлид))[/?.!]*",
        question.casefold(),
    ):
        return PreparedQuery(query=question[:2000], intent="team")
    if re.fullmatch(
        r"(?:какие (?:у меня задачи|задачи у меня)(?: в (?:jira|jiro|джире))?"
        r"|мои задачи(?: в (?:jira|jiro|джире))?)[?.!]*",
        question.casefold(),
    ):
        return PreparedQuery(query=question[:2000], intent="jira")
    active = leave_session() if leave_session else None
    if active and (kind := leave_kind_reply(question)):
        return PreparedQuery(
            query=question, intent="leave", leave=LeaveRequest(action="draft", kind=kind)
        )
    if active and (period := LEAVE_TIME_RANGE.fullmatch(question)):
        return _prepare_time_range(question, period, leave_profile)
    # Leave forms need structured extraction even when document query rewriting is off.
    leave_context = " ".join([question, *(h.content for h in history[-4:])])
    is_leave = re.search(
        r"отгул|отпуск|отсутстви|\bзаявк|\bBQES-[0-9]+|Annual Leave", leave_context, re.IGNORECASE
    )
    is_leave = bool(is_leave or active)
    new_leave = is_leave_start(question) or bool(
        is_leave
        and re.match(
            r"^(?:давай(?:те)?\s+)?(?:создадим|создай|оформим|оформи|подадим|подай|"
            r"хочу\s+(?:создать|оформить|взять))\b",
            question,
            re.I,
        )
    )
    if new_leave and re.fullmatch(
        r"(?:давай(?:те)?\s+)?(?:создадим|создай|оформим|оформи|подадим|подай)"
        r"(?:\s+новую)?(?:\s+заявку)?(?:\s+на\s+(?:отгул|отпуск))?[?!. ]*",
        question,
        re.I,
    ):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="draft", fresh=True)
        )
    if new_leave:
        # A new request must not inherit a prior issue key, dates or title.
        history = []
    if is_leave and re.fullmatch(
        r"(?:а\s+)?(?:(?:покажи|перечисли)\s+)?(?:другие|остальные|все|мои)\s+заявки"
        r"(?:\s+на\s+(?:отгул|отпуск))?[?!. ]*",
        question,
        re.I,
    ):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="my_requests")
        )
    if is_leave and re.search(
        r"проверь.*отправ|восстанов.*отправ|создалась.*заяв|ошиб.*отправ", question, re.I
    ):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="recover")
        )
    if is_leave and re.search(r"почему.*откл|причин.*отказ|причин.*отклон", question, re.I):
        keys = re.findall(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", question)
        return PreparedQuery(
            query=question[:2000],
            intent="leave",
            leave=LeaveRequest(action="refusal", issue_key=keys[-1] if keys else ""),
        )
    if (
        is_leave
        and re.search(r"последн.*заяв|заяв.*последн", question, re.I)
        and not re.search(
            r"чернов|откл|одобр|ожида|причин|исправ|январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр|\d|недел|месяц|год|тип|вид",
            question,
            re.I,
        )
    ):
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="latest")
        )
    if (
        is_leave
        and re.match(
            r"^(?:давай\s+)?(?:подготовь|подготовим|исправь|исправим|переделай)", question, re.I
        )
        and re.search(r"отклон|после отказа|на основе", question, re.I)
    ):
        keys = re.findall(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", question)
        return PreparedQuery(
            query=question[:2000],
            intent="leave",
            leave=LeaveRequest(action="revise_refused", issue_key=keys[-1] if keys else ""),
        )
    asks_count = re.search(r"сколько|количество|число", question, re.I)
    filtered_count = re.search(
        r"сегодня|вчера|недел|месяц|год|одобр|откл|ожида|соглас|закры|откры|за\s|с\s+\d"
        r"|личн|ежегод|неоплач|оплач|Annual|Personal|Unpaid|семейн|\bвид|\bтип",
        question,
        re.I,
    )
    if is_leave and asks_count and re.search(r"заяв", question, re.I) and not filtered_count:
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="count")
        )
    # Options for an active leave form are live Jira data, even with rewriting off.
    # Keep explicit questions about company/legal entitlements in document search.
    asks_options = re.search(r"каки[еех]|что|перечисли|покажи|выбрать", question, re.I)
    names_options = re.search(r"тип|вид|вариант|выбрать", question, re.I)
    asks_policy = re.search(
        r"закон|кодекс|трудов|политик|правил|регламент|положен|компани", question, re.I
    )
    choice_topic = re.search(r"отгул|отпуск|отсутстви", question, re.I) or re.fullmatch(
        r"(?:а\s+)?(?:какие|какой|какую)\s+(?:есть\s+)?(?:ещ[её]\s+)?"
        r"(?:варианты|типы|виды|вид|тип|форму)(?:\s+(?:доступны|выбрать))?[?!. ]*",
        question,
        re.I,
    )
    if (
        asks_options
        and names_options
        and not choice_topic
        and re.search(r"\bзадач", question, re.I)
    ):
        return PreparedQuery(query=question[:2000])
    if is_leave and choice_topic and asks_options and names_options and not asks_policy:
        return PreparedQuery(
            query=question[:2000], intent="leave", leave=LeaveRequest(action="fields")
        )
    if not config.query_rewrite_enabled and not is_leave:
        return PreparedQuery(query=question[:2000])
    runtime = {}
    if is_leave and leave_profile is not None:
        try:
            timezone = leave_profile().get("timeZone")
            if timezone:
                now = datetime.now(ZoneInfo(timezone))
                runtime = {
                    "today": now.date().isoformat(),
                    "timezone": timezone,
                    "timezone_source": "Jira profile",
                }
        except (JiraError, ZoneInfoNotFoundError, ValueError, TypeError):
            # Without trusted timezone context ask the user; never guess an offset.
            runtime = {}
    if active and not new_leave:
        runtime["saved_draft"] = active["payload"]
    try:
        result = llm.structured(
            QUERY_PROMPT,
            {
                "question": question,
                "history": [item.model_dump() for item in history],
                "runtime": runtime,
            },
            PreparedQuery,
            deadline,
        )
    except AgentError as error:
        if error.code != "INVALID_AGENT_RESPONSE" or not is_leave:
            raise
        return PreparedQuery(
            query=question[:2000],
            intent="leave",
            needs_clarification=True,
            clarification="Не удалось разобрать данные заявки. Укажите одним сообщением "
            "вид отсутствия, дату, время начала и окончания и часовой пояс. "
            "Заявка не отправлена.",
        )
    result.leave.fresh = new_leave
    if new_leave:
        result.intent = "leave"
        result.leave.action = "draft"
        result.leave.issue_key = ""
        result.leave.confirmation_id = ""
        result.needs_clarification = False
        result.clarification = ""
    if result.intent == "leave" and (
        result.leave.action in {"confirm", "cancel", "delete_drafts"}
        or result.leave.confirmation_id
    ):
        return PreparedQuery(
            query=question[:2000],
            intent="leave",
            needs_clarification=True,
            clarification="Для отправки используйте кнопки под подготовленной заявкой.",
        )
    if result.needs_clarification and not result.clarification.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформулирован уточняющий вопрос.")
    if not result.query.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформирован поисковый запрос.")
    return result

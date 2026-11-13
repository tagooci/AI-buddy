"""Bounded conversation context and optional standalone-question rewriting."""

import re

from agent.clients.llm import LLMClient
from agent.config import AgentConfig
from agent.prompts import QUERY_PROMPT
from agent.schemas import AgentError, Deadline, HistoryMessage, PreparedQuery


def select_history(
    history: list[HistoryMessage],
    config: AgentConfig,
) -> list[HistoryMessage]:
    selected: list[HistoryMessage] = []
    remaining = config.history_max_chars
    for raw in reversed(history[-config.history_limit :]):
        item = HistoryMessage.model_validate(raw)
        if len(item.content) > remaining:
            break
        selected.append(item)
        remaining -= len(item.content)
    return list(reversed(selected))


def prepare(
    question: str,
    history: list[HistoryMessage],
    llm: LLMClient,
    config: AgentConfig,
    deadline: Deadline,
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
    if not config.query_rewrite_enabled:
        return PreparedQuery(query=question[:2000])
    result = llm.structured(
        QUERY_PROMPT,
        {"question": question, "history": [item.model_dump() for item in history]},
        PreparedQuery,
        deadline,
    )
    if result.needs_clarification and not result.clarification.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформулирован уточняющий вопрос.")
    if not result.query.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформирован поисковый запрос.")
    return result

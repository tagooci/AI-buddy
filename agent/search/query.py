"""Bounded conversation context and optional standalone-question rewriting."""

from agent.config import AgentConfig
from agent.prompts import QUERY_PROMPT
from agent.schemas import AgentError, HistoryMessage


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


def validate_question(question: str, config: AgentConfig) -> None:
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


def prepare(question, history, llm, config, deadline, *, task=None, feedback=None, attempted=None):
    from agent.routing import select_tool

    validate_question(question, config)
    return select_tool(
        question, history, llm, deadline, task=task, feedback=feedback, attempted=attempted
    )


def rewrite_query(question, llm, config, deadline):
    from agent.schemas import SearchQuery

    if not config.query_rewrite_enabled:
        return question
    result = llm.structured(QUERY_PROMPT, {"question": question}, SearchQuery, deadline)
    if not result.query.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформирован поисковый запрос.")
    return result.query.strip()

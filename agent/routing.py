"""Semantic tool selection from capability descriptions; no user-phrase matching."""

from agent.planning import planned_selection
from agent.prompts import EVIDENCE_PROMPT, ROUTING_PROMPT, UNDERSTAND_PROMPT
from agent.schemas import (
    AgentError,
    EvidenceReview,
    HistoryMessage,
    PreparedQuery,
    ToolSelection,
    UnderstoodRequest,
)

TOOL_CATALOG = [
    {
        "name": "read_onboarding",
        "description": "Личный прогресс адаптации и Backend: пункты, этапы, отметки выполнения. "
        "Только чтение текущего пользователя. Полезен для планирования обучения и встречи "
        "с наставником. Невыполненность не доказывает наличие блокера.",
    },
    {
        "name": "manage_leave",
        "description": "Заявки Jira на отсутствие: формы и их актуальные варианты, сбор полей, "
        "черновики и продолжение заполнения, поиск и подсчёт заявок с фильтрами, "
        "статусы, согласования, отказы и восстановление результата отправки. "
        "Подготовка заявки не отправляет её: отправка требует отдельного подтверждения. "
        "Общие правила отпусков находятся в документах. Последний вопрос важнее старой темы.",
    },
    {
        "name": "get_my_team",
        "description": "Актуальный состав команды текущего пользователя: имена людей, роли, обязанности, "
        "наставничество, контакты. Подтверждает наличие конкретного человека и его роль "
        "только в доступных командах. Не описывает общие регламенты компании.",
    },
    {
        "name": "read_github",
        "description": "Статус и отзывы по pull request на GitHub. Читает список PR, последний PR "
        "текущего стажёра или PR по номеру из подключённого репозитория. "
        "Читает статус CI и названия упавших проверок последнего коммита PR. Показывает открытые PR "
        "текущего стажёра с упавшими проверками или запросом правок.",
    },
    {
        "name": "read_jira",
        "description": "Актуальные задачи, исполнители, статусы, описания, комментарии и доски Jira. "
        "Только чтение. Пользователя и доступ задаёт сервер. Не даёт инструкций по процессам.",
    },
    {
        "name": "search_documents",
        "description": "Поиск по базе знаний: инструкции, регламенты, определения, общие процессы. "
        "Документы не подтверждают текущий состав команды, наличие конкретного сотрудника "
        "или текущее состояние назначенных пользователю задач.",
    },
    {
        "name": "read_conversation",
        "description": "Доступная часть истории этого чата: что пользователь спрашивал и что помощник "
        "отвечал. Предыдущие ответы помощника не подтверждают актуальные факты компании.",
    },
]

TOOL_INTENTS = {
    "read_onboarding": "onboarding",
    "manage_leave": "leave",
    "get_my_team": "team",
    "read_jira": "jira",
    "read_github": "github",
    "search_documents": "documents",
    "read_conversation": "conversation",
}
INTENT_TOOLS = {value: key for key, value in TOOL_INTENTS.items()}


def require_clarification_text(result):
    if result.needs_clarification and not result.clarification.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформулирован уточняющий вопрос.")


def understand(question, history, llm, config, deadline, *, runtime=None):
    from agent.search.query import validate_question

    validate_question(question, config)
    result = llm.structured(
        UNDERSTAND_PROMPT,
        {
            "question": question,
            "history": [h.model_dump() for h in history],
            "runtime": runtime or {},
            "tools": TOOL_CATALOG,
        },
        UnderstoodRequest,
        deadline,
    )
    require_clarification_text(result)
    if not result.question.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не восстановлен вопрос пользователя.")
    return result


def select_tool(question, history, llm, deadline, *, task=None, feedback=None, attempted=None):
    result = planned_selection(task, attempted)
    if result is None:
        result = llm.structured(
            ROUTING_PROMPT,
            {
                "task": task or {"question": question},
                "history": [HistoryMessage.model_validate(h).model_dump() for h in history],
                "tools": TOOL_CATALOG,
                "previous_tools": attempted or [],
                "feedback": feedback,
            },
            ToolSelection,
            deadline,
        )
    require_clarification_text(result)
    return PreparedQuery(
        query=(result.search_query.strip() or (task or {}).get("question", question))[:2000],
        intent=TOOL_INTENTS[result.tool],
        jira=result.jira,
        github=result.github,
        needs_clarification=result.needs_clarification,
        clarification=result.clarification,
    )


def assess_evidence(task, tool, records, llm, deadline):
    result = llm.structured(
        EVIDENCE_PROMPT,
        {"task": task, "tool": tool, "capabilities": TOOL_CATALOG, "records": records},
        EvidenceReview,
        deadline,
    )
    if result.verdict == "ambiguous" and not result.clarification.strip():
        raise AgentError("INVALID_AGENT_RESPONSE", "Не сформулировано уточнение по данным.")
    return result

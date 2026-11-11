from contracts.agent import AgentAnswer, HistoryMessage


def get_stub_answer(question: str, history: list[HistoryMessage]) -> AgentAnswer:
    """Temporary backend response, without calling an agent or a model."""
    return AgentAnswer(
        content="Это тестовый ответ бэкенда. Поиск по Playbook ещё не подключён.",
        status="insufficient_context",
        sources=[],
    )

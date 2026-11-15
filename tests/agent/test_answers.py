import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent.ingestion.index import index_documents
from agent.schemas import (
    AgentError,
    EvidenceReview,
    GenerationResult,
    HistoryMessage,
    JiraRequest,
    RequestTask,
    SearchQuery,
    SourceDocument,
    ToolSelection,
    UnderstoodRequest,
)
from agent.service import Agent


class Model:
    """Deterministic responses at the model boundary for one scenario."""

    def __init__(self, tool, *, generation=None, tasks=None, verdict="sufficient", jira=None):
        self.tool = tool
        self.generation = generation
        self.tasks = tasks or []
        self.verdict = verdict
        self.jira = jira or JiraRequest()
        self.records = []

    def structured(self, prompt, payload, schema, deadline):
        if schema is UnderstoodRequest:
            return schema(
                question=payload["question"], required_facts=["Тестовый факт"], tasks=self.tasks
            )
        if schema is ToolSelection:
            return schema(tool=self.tool, jira=self.jira)
        if schema is EvidenceReview:
            return schema(verdict=self.verdict, reason="Синтетическая проверка сведений")
        if schema is SearchQuery:
            return schema(query=payload["question"])
        if schema is GenerationResult:
            self.records = payload.get("HISTORY", payload.get("RECORDS", []))
            return schema.model_validate(self.generation(self.records))
        pytest.fail(f"Unexpected model schema: {schema}")

    def chat(self, messages, deadline, *, response_schema):
        self.records = json.loads(messages[-1]["content"])["SOURCES"]
        return {"content": json.dumps(self.generation(self.records))}


@pytest.mark.parametrize("invented_reference", [False, True])
def test_playbook_answer_cites_only_indexed_evidence(corpus, invented_reference):
    config, engine, prefix = corpus
    text = "Код лаборатории — бирюзовый."
    document = SourceDocument(
        f"{prefix}/start.md",
        "Тестовый справочник",
        config.source_url_prefix + "start.md",
        f"# Лаборатория\n\n{text}",
        "v1",
    )
    embeddings = SimpleNamespace(embed=lambda texts, deadline: [[1.0, 0.0] for _ in texts])
    index_documents([document], config, connect=engine.begin, embeddings=embeddings)
    model = Model(
        "search_documents",
        generation=lambda records: {
            "content": text,
            "status": "answered",
            "source_ids": ["unknown" if invented_reference else records[0]["id"]],
        },
    )
    agent = Agent(config, connect=engine.begin, llm=model, embeddings=embeddings)
    if invented_reference:
        with pytest.raises(AgentError) as failure:
            agent.answer("Какой код лаборатории?", [])
        assert failure.value.code == "INVALID_AGENT_RESPONSE"
        return

    answer = agent.answer("Какой код лаборатории?", [])
    assert answer.status == "answered"
    assert answer.basis == "documents"
    assert answer.content == text
    assert len(answer.sources) == 1
    source = answer.sources[0]
    assert (source.url, source.version) == (document.url, "v1")
    assert text in source.quote
    assert source.quote in document.content


@pytest.mark.parametrize("invented_reference", [False, True])
def test_recall_is_grounded_in_available_history(config, invented_reference):
    config = replace(config, history_limit=1)
    history = [
        HistoryMessage(role="user", content="Старый вопрос"),
        HistoryMessage(role="user", content="Где тестовый справочник?"),
    ]
    model = Model(
        "read_conversation",
        generation=lambda records: {
            "content": history[-1].content,
            "status": "answered",
            "source_ids": ["unknown" if invented_reference else records[0]["id"]],
        },
    )
    connect = Mock(side_effect=AssertionError("Conversation recall must not read PostgreSQL"))
    agent = Agent(config, connect=connect, llm=model)
    if invented_reference:
        with pytest.raises(AgentError) as failure:
            agent.answer("Что я спросил?", history)
        assert failure.value.code == "INVALID_AGENT_RESPONSE"
    else:
        answer = agent.answer("Что я спросил?", history)
        assert (answer.status, answer.basis, answer.sources) == ("answered", "conversation", [])
        assert answer.content == history[-1].content
    assert [row["content"] for row in model.records] == [history[-1].content]
    connect.assert_not_called()


def test_empty_history_does_not_produce_an_answer_with_invented_evidence(config):
    model = Model("read_conversation")
    answer = Agent(config, llm=model).answer("Каким был мой предыдущий вопрос?", [])
    assert answer.status == "insufficient_context"
    assert answer.sources == []


def test_clarification_does_not_invoke_external_provider(config):
    model = Model("read_jira", jira=JiraRequest(action="task"))
    jira_factory = Mock(side_effect=AssertionError("No task key supplied"))
    answer = Agent(config, llm=model, jira_factory=jira_factory, user_id=uuid4()).answer(
        "Какой у неё статус?", []
    )
    assert answer.status == "needs_clarification"
    assert "ключ задачи" in answer.content
    jira_factory.assert_not_called()


def test_compound_answer_preserves_successful_part_when_jira_fails(config):
    model = Model(
        "read_conversation",
        tasks=[
            RequestTask(
                question="Последний вопрос", required_facts=["Текст"], tool="read_conversation"
            ),
            RequestTask(
                question="Мои задачи",
                required_facts=["Список"],
                tool="read_jira",
                jira=JiraRequest(action="my_tasks"),
                response_kind="list",
            ),
        ],
        generation=lambda records: {
            "content": records[0]["content"],
            "status": "answered",
            "source_ids": [records[0]["id"]],
        },
    )
    jira = Mock(side_effect=AgentError("JIRA_UNAVAILABLE", "Синтетический сбой", retryable=True))
    answer = Agent(config, llm=model, jira_factory=jira, user_id=uuid4()).answer(
        "Напомни мой вопрос и покажи задачи",
        [HistoryMessage(role="user", content="Где справочник?")],
    )
    results = {task.question: task for task in answer.task_results}
    assert answer.status == "answered"
    assert "Где справочник?" in answer.content
    assert results["Последний вопрос"].state == "complete"
    assert results["Мои задачи"].state == "unavailable"
    assert results["Мои задачи"].error_code == "JIRA_UNAVAILABLE"
    assert results["Мои задачи"].retryable is True


@pytest.mark.parametrize("question", ["", "  ", "Нулевой\x00символ", "x" * 10001, "\ud800"])
def test_invalid_question_does_not_reach_model(config, question):
    llm = Mock()
    with pytest.raises(AgentError) as failure:
        Agent(config, llm=llm).answer(question, [])
    assert failure.value.code == "INVALID_REQUEST"
    assert not llm.mock_calls


def test_jira_lists_assigned_tasks_across_pages_with_source_links(config):
    from agent.clients.jira import JiraConfig
    from agent.tools.jira import JiraTools

    def issue(number, summary):
        return {
            "id": str(number),
            "key": f"DEMO-{number}",
            "fields": {"summary": summary, "status": {"name": "В работе"}},
        }

    provider = Mock()
    provider.config = JiraConfig(
        "https://jira.example.test",
        "fixture@example.test",
        "synthetic-token",
        account_id="intern-1",
    )
    provider.issues.side_effect = [
        {
            "issues": [issue(1, "Разобрать тестовый проект")],
            "nextPageToken": "page-2",
            "isLast": False,
        },
        {"issues": [issue(2, "Подготовить пример")], "isLast": True},
    ]
    model = Model("read_jira")
    model.tasks = [
        RequestTask(
            question="Мои задачи",
            required_facts=["Назначенные задачи"],
            tool="read_jira",
            jira=JiraRequest(action="my_tasks"),
            response_kind="list",
        )
    ]

    result = Agent(
        config, llm=model, jira_factory=lambda deadline: JiraTools(provider), user_id=uuid4()
    ).answer("Перечисли мои задачи", [])
    assert result.status == "answered"
    for number in (1, 2):
        assert f"DEMO-{number}" in result.content
    assert {source.url for source in result.sources} == {
        "https://jira.example.test/browse/DEMO-1",
        "https://jira.example.test/browse/DEMO-2",
    }
    calls = [call.kwargs for call in provider.issues.call_args_list]
    assert [call["next_page_token"] for call in calls] == [None, "page-2"]
    assert all('assignee = "intern-1"' in call["jql"] for call in calls)


def test_completed_checkpoint_returns_same_answer_without_repeating_model_call(config):
    from langgraph.checkpoint.memory import InMemorySaver

    from agent.graph import build_graph, drive_graph
    from agent.schemas import Deadline

    generation = Mock(
        side_effect=lambda records: {
            "content": records[0]["content"],
            "status": "answered",
            "source_ids": [records[0]["id"]],
        }
    )
    model = Model("read_conversation", generation=generation)
    saver = InMemorySaver()
    agent = Agent(config, llm=model)
    thread = str(uuid4())
    history = [HistoryMessage(role="user", content="Синтетический вопрос")]
    original = drive_graph(
        build_graph(agent, saver, Deadline.after(10)), thread, "Что я спросил?", history
    )
    reloaded = drive_graph(
        build_graph(agent, saver, Deadline.after(10)), thread, "Что я спросил?", history
    )
    assert original is not None
    assert reloaded == original
    generation.assert_called_once()


def test_dependent_plan_uses_jira_evidence_and_retains_source(corpus):
    from agent.tools.jira import JiraTools

    config, engine, prefix = corpus
    document = SourceDocument(
        f"{prefix}/procedure.md",
        "Тестовая инструкция калибровки",
        config.source_url_prefix + "procedure.md",
        "# Калибровка экрана\n\nПроверьте янтарный индикатор.",
        "fixture-version",
    )
    embeddings = SimpleNamespace(embed=lambda texts, deadline: [[1.0, 0.0] for _ in texts])
    index_documents([document], config, connect=engine.begin, embeddings=embeddings)
    provider = Mock()
    provider.config.base_url = "https://jira.example.test"
    provider.issue.return_value = {
        "id": "42",
        "key": "DEMO-42",
        "fields": {
            "summary": "Калибровка экрана",
            "description": "Проверить тестовый индикатор",
            "status": {"name": "В работе"},
        },
    }

    def generation(records):
        assert {r["kind"] for r in records} >= {"jira_task", "document"}
        ids = [r["id"] for r in records if r["kind"] in {"jira_task", "document"}]
        assert len(set(ids)) == len(ids)
        return {
            "status": "answered",
            "content": f"Сначала проверьте индикатор DEMO-42 ({ids[0]}).",
            "source_ids": ids,
        }

    model = Model(
        "read_jira",
        generation=generation,
        tasks=[
            RequestTask(
                question="Найти DEMO-42",
                required_facts=["Описание"],
                tool="read_jira",
                jira=JiraRequest(action="task", issue_key="DEMO-42"),
            ),
            RequestTask(
                question="Найти инструкцию",
                required_facts=["Шаги"],
                tool="search_documents",
                depends_on=[0],
            ),
            RequestTask(
                question="План",
                required_facts=["Порядок действий"],
                mode="synthesize",
                depends_on=[0, 1],
            ),
        ],
    )
    result = Agent(
        config,
        connect=engine.begin,
        embeddings=embeddings,
        llm=model,
        user_id=uuid4(),
        jira_factory=lambda deadline: JiraTools(provider),
    ).answer("Подготовь план первой задачи", [])
    assert result.status == "answered"
    assert "DEMO-42" in result.content
    assert all(record["id"] not in result.content for record in model.records)
    assert {source.url for source in result.sources} == {
        document.url,
        "https://jira.example.test/browse/DEMO-42",
    }
    assert {part.state for part in result.task_results} == {"complete"}


def test_multi_pr_answer_keeps_successful_pr_when_another_is_unavailable(config):
    from contracts.agent import AgentAnswer, AgentSource

    source = AgentSource(
        title="PR #7",
        document_path="github/7",
        section="GitHub",
        url="https://github.com/fixture/demo/pull/7",
        version="fixture",
        quote="PR #7 открыт",
    )

    def read(request, deadline):
        if request.number == 8:
            raise AgentError("GITHUB_NOT_FOUND", "Синтетический PR не найден")
        assert request.number == 7
        return AgentAnswer(content=source.quote, sources=[source], status="answered", basis="tools")

    result = Agent(config, github_reader=read, llm=Mock()).answer("Покажи PR #7 и PR #8", [])
    assert result.status == "answered"
    assert result.sources == [source]
    assert {part.question: part.error_code for part in result.task_results} == {
        "PR #7": None,
        "PR #8": "GITHUB_NOT_FOUND",
    }


@pytest.mark.parametrize(("ordinal", "expected"), [("вторым", 7), ("третьим", None)])
def test_github_followup_resolves_ordinal_against_last_visible_list(config, ordinal, expected):
    from contracts.agent import AgentAnswer

    read = Mock(
        return_value=AgentAnswer(
            content="Тестовый PR", sources=[], status="answered", basis="tools"
        )
    )
    agent = Agent(
        config, github_reader=read, llm=Mock(), dialogue_context={"github_pr_list": [12, 7]}
    )
    result = agent.answer(f"Что с {ordinal} PR в списке?", [])
    if expected is None:
        assert result.status == "needs_clarification"
        read.assert_not_called()
    else:
        assert result.status == "answered"
        assert read.call_args.args[0].number == expected


@pytest.mark.parametrize("found", [1, 2])
def test_jira_board_search_reads_tasks_only_when_board_is_unambiguous(config, found):
    from contracts.jira import JiraBoard, JiraPage, JiraTask

    tools = Mock()
    tools.list_boards.return_value = JiraPage[JiraBoard](
        items=[
            JiraBoard(id=index, name=f"Тестовая доска {index}", type="scrum")
            for index in range(1, found + 1)
        ],
        has_more=False,
    )
    task = JiraTask(
        id="1",
        key="DEMO-1",
        summary="Проверить стенд",
        status="В работе",
        url="https://jira.example.test/browse/DEMO-1",
    )
    tools.get_board_tasks.return_value = JiraPage[JiraTask](items=[task], has_more=False)
    model = Model(
        "read_jira",
        tasks=[
            RequestTask(
                question="Задачи доски",
                required_facts=["Список задач"],
                tool="read_jira",
                response_kind="list",
                jira=JiraRequest(action="board_tasks", board_name="Тестовая"),
            ),
        ],
    )
    result = Agent(config, llm=model, jira_factory=lambda deadline: tools, user_id=uuid4()).answer(
        "Какие задачи на тестовой доске?", []
    )
    if found == 1:
        assert result.status == "answered"
        assert "DEMO-1" in result.content and result.sources[0].url == task.url
        assert tools.get_board_tasks.call_args.args == (1,)
    else:
        assert result.status == "needs_clarification"
        assert all(board.name in result.content for board in tools.list_boards.return_value.items)
        tools.get_board_tasks.assert_not_called()

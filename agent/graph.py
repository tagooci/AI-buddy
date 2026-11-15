"""Checkpointable RAG. State contains only JSON-compatible values."""

import logging
import re
from dataclasses import asdict
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from agent.clients.llm import parse_json_content
from agent.conversation import history_records, validate_conversation
from agent.leave_flow import run_leave
from agent.leave_preparation import prepare_leave
from agent.presentation import render_list, unavailable_text
from agent.prompts import ANSWER_PROMPT, CONVERSATION_PROMPT, TOOL_ANSWER_PROMPT
from agent.routing import INTENT_TOOLS, assess_evidence, understand
from agent.schemas import (
    AgentAnswer,
    AgentError,
    AgentSource,
    Deadline,
    EvidenceReview,
    GenerationResult,
    GitHubRequest,
    HistoryMessage,
    JiraRequest,
    LeaveRequest,
    PreparedQuery,
    SearchCandidate,
)
from agent.search.context import build_context
from agent.search.fusion import fuse
from agent.search.lexical import search as lexical_search
from agent.search.query import prepare, rewrite_query, select_history
from agent.search.rerank import rerank
from agent.search.semantic import ensure_index
from agent.search.semantic import search as semantic_search
from agent.tool_results import missing_jira_argument, read_jira, read_team, validate_tool_answer
from contracts.agent import TaskResult

logger = logging.getLogger(__name__)

PR_NUMBER = re.compile(
    r"\b(?:PR|пул[- ]?реквест\w*)\s*((?:[#№]\s*)?[1-9][0-9]{0,9}\b"
    r"(?:\s*(?:,|и)\s*(?:[#№]\s*)?[1-9][0-9]{0,9}\b)*)",
    re.I,
)
PR_NUMBER_LIST = re.compile(
    r"\s*(?:скажи[, ]+)?(?:что\s+(?:там\s+)?с|покажи|статус)\s+"
    r"(?:PR\s*[#№]?\s*[0-9]+)(?:\s*(?:,|и)\s*(?:PR\s*)?[#№]?\s*[0-9]+)+[?!.\s]*",
    re.I,
)
PR_CHECKS = re.compile(
    r"\b(?:CI|GitHub Actions|Ruff|провер[а-яё]*|тест[а-яё]*|линтер[а-яё]*)\b", re.I
)
PR_CI_QUESTION = re.compile(
    r"\s*(?:что\s+с|как\s+там|покажи|статус)\s+(?:CI|проверками|проверки)"
    r"\s+(?:в|для)\s+PR\s*[#№]?\s*[1-9][0-9]{0,9}[?!.\s]*",
    re.I,
)
PR_ATTENTION = re.compile(
    r"\s*какие\s+(?:мои|у\s+меня)\s+(?:PR|пул[- ]?реквесты)\s+требуют\s+внимания[?!.\s]*",
    re.I,
)
PR_FAILED_CHECKS = re.compile(
    r"\s*(?:что\s+(?:конкретно\s+)?упало|почему\s+упал(?:о|и)?(?:\s+CI)?)"
    r"\s+в\s+PR\s*[#№]?\s*[1-9][0-9]{0,9}[?!.\s]*",
    re.I,
)
PR_REVIEW_QUESTION = re.compile(
    r"\s*(?:а\s+)?кто\s+(?:одобрил|апрувнул|отклонил|запросил\s+правки)\s+"
    r"(?:в\s+)?(?:PR|пул[- ]?реквест)\s*[#№]?\s*[1-9][0-9]{0,9}[?!.\s]*",
    re.I,
)
PR_ORDINAL = re.compile(
    r"\s*(?:а\s+)?(?:кто(?:\s+и\s+когда)?\s+закрыл|что\s+(?:там\s+)?с)\s+"
    r"(перв|втор|трет)[а-яё]+(?:\s+(?:PR|пул[- ]?реквест\w*))?"
    r"(\s+(?:в\s+списке|из\s+списка))?[?!.\s]*",
    re.I,
)
LATEST_PR = re.compile(r"\b(?:последн\w*|новейш\w*)\s+(?:мой\s+)?(?:PR|пул[- ]?реквест\w*)\b", re.I)

LIST_MY_PRS = re.compile(r"\bкакие\s+(?:у\s+меня\s+)?(?:есть\s+)?(?:PR|пул[- ]?реквесты)\b", re.I)


def explicit_pr_request(question):
    return PR_NUMBER.search(question) or LATEST_PR.search(question) or LIST_MY_PRS.search(question)


def pr_numbers(question):
    return list(
        dict.fromkeys(
            int(number)
            for match in PR_NUMBER.finditer(question)
            for number in re.findall(r"[0-9]+", match[1])
        )
    )


def read_multiple_prs(reader, request, numbers, deadline):
    results = []
    sources = []
    for number in numbers:
        label = f"PR #{number}"
        try:
            answer = reader(
                request.model_copy(update={"action": "latest", "number": number}), deadline
            )
        except AgentError as error:
            results.append(
                TaskResult(
                    question=label,
                    content=f"**{label}** — {error.message}",
                    state="unavailable",
                    error_code=error.code,
                    retryable=error.retryable,
                )
            )
            continue
        sources.extend(source for source in answer.sources if source not in sources)
        results.append(
            TaskResult(
                question=label,
                content=answer.content,
                state={
                    "answered": "complete",
                    "needs_clarification": "needs_input",
                    "insufficient_context": "insufficient",
                }[answer.status],
            )
        )
    states = {result.state for result in results}
    return AgentAnswer(
        content="\n\n".join(result.content for result in results),
        status=(
            "answered"
            if "complete" in states
            else "needs_clarification"
            if "needs_input" in states
            else "insufficient_context"
        ),
        task_results=results,
        sources=sources,
        basis="tools",
    ).model_dump()


class RAGState(TypedDict, total=False):
    question: str
    history: list[dict]
    prepared: dict
    candidates: list[dict]
    selected: list[dict]
    records: list[dict]
    sources: dict
    raw: dict
    answer: dict
    trusted_leave: bool
    tool_records: list[dict]
    task: dict
    attempted_tools: list[str]
    reselections: int
    assessment: dict
    tasks: list[dict]
    task_index: int
    results: list[dict]
    entity_records: list[dict]
    task_error: dict
    prior_results: list[dict]


def dump_candidate(candidate):
    return {
        key: str(value) if isinstance(value, UUID) else value
        for key, value in asdict(candidate).items()
    }


def load_candidate(raw):
    values = dict(raw)
    for key in ("id", "document_id", "parent_section_id"):
        if values.get(key):
            values[key] = UUID(values[key])
    return SearchCandidate(**values)


def build_graph(agent, checkpointer, deadline: Deadline):
    cfg = agent.config

    def understand_request(state):
        action = agent.trusted_leave_action
        if action is not None:
            prepared = PreparedQuery(
                query=state["question"][:2000],
                intent="leave",
                leave=LeaveRequest(action=action["decision"], confirmation_id=action["draft_id"]),
            )
            return {"prepared": prepared.model_dump(), "trusted_leave": True}
        history = select_history([HistoryMessage(**h) for h in state["history"]], cfg)
        active = (
            agent.leave_store.collecting(agent.user_id)
            if agent.leave_store and agent.user_id
            else None
        )
        question = state["question"]
        explicit_github = explicit_pr_request(question)
        if PR_ATTENTION.fullmatch(question) or PR_FAILED_CHECKS.fullmatch(question):
            github = (
                GitHubRequest(action="attention")
                if PR_ATTENTION.fullmatch(question)
                else GitHubRequest(failed_checks_only=True)
            )
            prepared = PreparedQuery(intent="github", query=question, github=github)
            return {"prepared": prepared.model_dump()}
        if any(
            pattern.fullmatch(question)
            for pattern in (PR_NUMBER_LIST, PR_CI_QUESTION, PR_REVIEW_QUESTION)
        ):
            prepared = PreparedQuery(intent="github", query=question)
            return {"prepared": prepared.model_dump()}
        ordinal = PR_ORDINAL.fullmatch(question)
        previous = getattr(agent, "dialogue_context", {}).get("github_pr_list")
        if ordinal and previous:
            number = {"перв": 1, "втор": 2, "трет": 3}[ordinal[1].casefold()]
            if ordinal[2] and number <= len(previous):
                number = previous[number - 1]
            elif ordinal[2]:
                number = None
            if number in previous:
                prepared = PreparedQuery(
                    intent="github", query=question, github=GitHubRequest(number=number)
                )
                return {"prepared": prepared.model_dump()}
            return {
                "answer": stop_answer(
                    state, "Уточните номер PR, например PR #3.", "needs_clarification"
                )
            }
        task = understand(
            question,
            [] if explicit_github else history,
            agent.llm,
            cfg,
            deadline,
            runtime={
                **getattr(agent, "dialogue_context", {}),
                **({"saved_draft": active["payload"]} if active else {}),
            },
        )
        update = {
            "history": [h.model_dump() for h in history],
            "task": task.tasks[0].model_dump() if task.tasks else task.model_dump(),
            "tasks": [t.model_dump() for t in task.tasks],
            "task_index": 0,
            "results": [],
            "attempted_tools": [],
            "reselections": 0,
        }
        # Understanding identifies intent; only execution can establish missing input.
        # Preserve the user's wording when the model cannot resolve it without a read.
        if task.needs_clarification and not task.tasks:
            update["task"] = {"question": state["question"], "required_facts": task.required_facts}
        if not task.tasks and explicit_github:
            update["task"]["question"] = question
        return update

    def current_question(state):
        return state.get("task", {}).get("question", state["question"])

    def stop_answer(state, content, status="insufficient_context"):
        intent = state.get("prepared", {}).get("intent", "documents")
        basis = "tools" if intent in {"team", "jira", "github", "leave"} else intent
        return AgentAnswer(content=content, status=status, sources=[], basis=basis).model_dump()

    def prepare_query(state):
        history = select_history([HistoryMessage(**h) for h in state["history"]], cfg)
        attempted = state.get("attempted_tools", [])
        question = current_question(state)
        prepared = prepare(
            question,
            [] if explicit_pr_request(question) else history,
            agent.llm,
            cfg,
            deadline,
            task={
                **state.get("task", {}),
                "runtime": {
                    **getattr(agent, "dialogue_context", {}),
                    "records": state.get("entity_records", []),
                    "prior_results": state.get("results", []),
                },
            },
            feedback=state.get("assessment"),
            attempted=attempted,
        )
        update = {
            "history": [h.model_dump() for h in history],
            "prepared": prepared.model_dump(),
            "records": [],
            "sources": {},
            "tool_records": [],
        }
        tool = INTENT_TOOLS[prepared.intent]
        logger.info("agent tool selected tool=%s previous_count=%d", tool, len(attempted))
        if prepared.needs_clarification and not (
            prepared.intent == "jira"
            and prepared.jira.action in {"my_tasks", "boards"}
            and not prepared.jira.board_name
        ):
            update["answer"] = stop_answer(state, prepared.clarification, "needs_clarification")
        elif tool in attempted:
            update["answer"] = stop_answer(
                state, "Доступные источники пока не позволяют подтвердить ответ. Уточните вопрос."
            )
        else:
            update["attempted_tools"] = [*attempted, tool]
            missing = missing_jira_argument(prepared.jira) if prepared.intent == "jira" else None
            if missing:
                update["answer"] = stop_answer(state, missing, "needs_clarification")
        return update

    def rewrite_search(state):
        prepared = dict(state["prepared"])
        prepared["query"] = rewrite_query(current_question(state), agent.llm, cfg, deadline)
        return {"prepared": prepared}

    def review_evidence(state):
        choices = [r for r in state.get("tool_records", []) if r.get("kind") == "board_choices"]
        if choices:
            items = choices[0]["data"].get("items", [])
            text = (
                ("Какую доску использовать? " + "; ".join(i["name"] for i in items))
                if items
                else "Доступные доски с таким названием не найдены. Уточните название."
            )
            return {"answer": stop_answer(state, text, "needs_clarification")}
        intent = state["prepared"]["intent"]
        if intent == "documents":
            records = state.get("records", [])
        elif intent == "conversation":
            records = history_records(state["history"])
        else:
            records = [
                {k: v for k, v in record.items() if k != "source"}
                for record in state.get("tool_records", [])
            ]
        review = assess_evidence(
            state.get("task", {"question": state["question"]}),
            INTENT_TOOLS[intent],
            records,
            agent.llm,
            deadline,
        )
        if (
            intent in {"documents", "conversation"}
            and not records
            and review.verdict == "sufficient"
        ):
            review = EvidenceReview(verdict="insufficient", reason="В источнике нет записей.")
        logger.info(
            "agent evidence reviewed tool=%s verdict=%s reselections=%d",
            INTENT_TOOLS[intent],
            review.verdict,
            state.get("reselections", 0),
        )
        update = {"assessment": review.model_dump()}
        if review.verdict == "wrong_source" and state.get("reselections", 0) < 1:
            update["reselections"] = state.get("reselections", 0) + 1
        elif review.verdict == "ambiguous":
            update["answer"] = stop_answer(state, review.clarification, "needs_clarification")
        elif review.verdict != "sufficient":
            update["answer"] = stop_answer(
                state,
                "В доступных данных недостаточно сведений для подтверждённого ответа. "
                "Уточните вопрос или обратитесь к наставнику.",
            )
        return update

    def after_review(state):
        if state.get("answer"):
            return "finish_task"
        if state["assessment"]["verdict"] == "wrong_source":
            return "prepare"
        return {
            "documents": "generate",
            "conversation": "conversation_generate",
            "team": "tool_generate",
            "jira": "tool_generate",
            "leave": "tool_generate",
        }[state["prepared"]["intent"]]

    def conversation_generate(state):
        if not state["history"]:
            return {
                "answer": AgentAnswer(
                    content="В доступной истории пока нет предыдущих сообщений. "
                    "Я не могу перечислить ваши прошлые вопросы.",
                    status="insufficient_context",
                    sources=[],
                    basis="conversation",
                ).model_dump()
            }
        result = agent.llm.structured(
            CONVERSATION_PROMPT,
            {"question": current_question(state), "HISTORY": history_records(state["history"])},
            GenerationResult,
            deadline,
        )
        return {"raw": result.model_dump()}

    def conversation_validate(state):
        deadline.remaining()
        return {"answer": validate_conversation(state["raw"], state["history"]).model_dump()}

    def leave_prepare(state):
        prepared = prepare_leave(
            current_question(state),
            [HistoryMessage(**h) for h in state["history"]],
            agent.llm,
            cfg,
            deadline,
            (lambda: agent.jira_factory(deadline).client.myself()) if agent.jira_factory else None,
            (lambda: agent.leave_store.collecting(agent.user_id))
            if agent.leave_store and agent.user_id
            else None,
        )
        if prepared.intent != "leave":
            return {
                "answer": stop_answer(
                    state, "Уточните действие с заявкой на отсутствие.", "needs_clarification"
                )
            }
        if prepared.leave.action == "draft":
            prepared.needs_clarification = False
        if prepared.needs_clarification:
            return {"answer": stop_answer(state, prepared.clarification, "needs_clarification")}
        return {"prepared": prepared.model_dump()}

    def leave_execute(state):
        result = run_leave(agent, LeaveRequest(**state["prepared"]["leave"]), deadline)
        if isinstance(result, AgentAnswer):
            return {"answer": result.model_dump()}
        return {"tool_records": result}

    def tool_read_result(state, records):
        update = {"tool_records": records}
        if state.get("task", {}).get("response_kind") == "list":
            answer = render_list(
                state["prepared"]["intent"],
                records,
                state["prepared"].get("jira", {}).get("action"),
            )
            if answer:
                update["answer"] = answer.model_dump()
        return update

    def team_read(state):
        return tool_read_result(state, read_team(agent, deadline))

    def jira_read(state):
        records = read_jira(agent, JiraRequest(**state["prepared"].get("jira", {})), deadline)
        if any(r.get("kind") == "board_choices" for r in records):
            return {"tool_records": records}
        return tool_read_result(state, records)

    def github_read(state):
        reader = getattr(agent, "github_reader", None)
        if reader is None:
            raise AgentError("GITHUB_CONFIGURATION_ERROR", "GitHub не настроен для этого профиля.")
        request = GitHubRequest(**state["prepared"].get("github", {}))
        question = current_question(state)
        numbers = pr_numbers(question)
        if numbers:
            if PR_CHECKS.search(question):
                request = request.model_copy(update={"checks": True})
            if len(numbers) > 6 or any(number > 2_147_483_647 for number in numbers):
                return {
                    "answer": stop_answer(
                        state, "Укажите до шести корректных номеров PR.", "needs_clarification"
                    )
                }
            if len(numbers) > 1:
                return {"answer": read_multiple_prs(reader, request, numbers, deadline)}
            request = request.model_copy(update={"action": "latest", "number": numbers[0]})
        elif LATEST_PR.search(question):
            request = request.model_copy(update={"action": "latest", "number": None})
        elif request.action != "attention" and LIST_MY_PRS.search(question):
            request = request.model_copy(update={"action": "list", "number": None})
        answer = reader(request, deadline)
        update = {"answer": answer.model_dump()}
        if request.action == "list" and answer.status == "answered":
            items = [
                int(source.url.rsplit("/", 1)[1])
                for source in answer.sources
                if re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", source.url)
            ]
            update["tool_records"] = [{"kind": "github_pr_list", "data": {"numbers": items}}]
        return update

    def tool_generate(state):
        result = agent.llm.structured(
            TOOL_ANSWER_PROMPT,
            {
                "question": current_question(state),
                "history": state["history"],
                "RECORDS": [
                    {k: v for k, v in record.items() if k != "source"}
                    for record in state["tool_records"]
                ],
            },
            GenerationResult,
            deadline,
        )
        return {"raw": result.model_dump()}

    def tool_validate(state):
        deadline.remaining()
        return {"answer": validate_tool_answer(state["raw"], state["tool_records"]).model_dump()}

    def retrieve(state):
        ensure_index(agent.connect, cfg, deadline)
        queries = list(
            dict.fromkeys(
                [current_question(state).strip()[:2000], state["prepared"]["query"].strip()]
            )
        )[: cfg.max_search_queries]
        vectors = agent.embeddings.embed(queries, deadline)
        rankings = []
        for query, vector in zip(queries, vectors, strict=True):
            rankings.extend(
                [
                    lexical_search(query, agent.connect, cfg, deadline),
                    semantic_search(vector, agent.connect, cfg, deadline),
                ]
            )
        return {
            "candidates": [
                dump_candidate(c) for c in fuse(rankings, k=cfg.rrf_k, limit=cfg.rerank_limit)
            ]
        }

    def rank(state):
        selected = rerank(
            state["prepared"]["query"],
            [load_candidate(c) for c in state["candidates"]],
            cfg,
            deadline,
        )
        return {"selected": [dump_candidate(c) for c in selected]}

    def context(state):
        records, sources = build_context(
            [load_candidate(c) for c in state["selected"]], agent.connect, cfg, deadline
        )
        update = {"records": records, "sources": {k: v.model_dump() for k, v in sources.items()}}
        return update

    def generate(state):
        import json

        messages = [
            {
                "role": "system",
                "content": ANSWER_PROMPT
                + "\nJSON schema:\n"
                + json.dumps(GenerationResult.model_json_schema(), ensure_ascii=False),
            },
            *state["history"],
            {
                "role": "user",
                "content": json.dumps(
                    {"question": current_question(state), "SOURCES": state["records"]},
                    ensure_ascii=False,
                ),
            },
        ]
        message = agent.llm.chat(messages, deadline, response_schema=GenerationResult)
        return {"raw": parse_json_content(message.get("content"))}

    def validate(state):
        answer = agent._validate(
            state["raw"], {k: AgentSource(**v) for k, v in state["sources"].items()}
        )
        deadline.remaining()
        return {"answer": answer.model_dump()}

    def finish_task(state):
        tasks = state.get("tasks", [])
        item = dict(state["answer"])
        error = state.get("task_error", {})
        item["task_results"] = item.get("task_results") or [
            TaskResult(
                question=current_question(state),
                content=item["content"],
                state="unavailable"
                if error
                else {
                    "answered": "complete",
                    "needs_clarification": "needs_input",
                    "insufficient_context": "insufficient",
                }[item["status"]],
                error_code=error.get("code"),
                retryable=error.get("retryable", False),
            ).model_dump()
        ]
        results = [*state.get("results", []), item]
        entity_records = [*state.get("entity_records", []), *state.get("tool_records", [])]
        index = state.get("task_index", 0) + 1
        if index < len(tasks):
            return {
                "results": results,
                "task_error": {},
                "entity_records": entity_records,
                "task_index": index,
                "task": tasks[index],
                "answer": None,
                "prepared": {},
                "records": [],
                "sources": {},
                "tool_records": [],
                "candidates": [],
                "selected": [],
                "raw": {},
                "assessment": {},
                "attempted_tools": [],
                "reselections": 0,
            }
        if len(results) == 1:
            return {"results": results, "entity_records": entity_records, "answer": item}
        sources = []
        for result in results:
            for source in result["sources"]:
                if source not in sources:
                    sources.append(source)
        answered = any(r["status"] == "answered" for r in results)
        status = (
            "answered"
            if answered
            else (
                "needs_clarification"
                if any(r["status"] == "needs_clarification" for r in results)
                else "insufficient_context"
            )
        )
        answer = AgentAnswer(
            content="\n\n".join(r["content"] for r in results),
            status=status,
            task_results=[TaskResult(**t) for r in results for t in r.get("task_results", [])],
            sources=sources,
            basis="tools",
            show_leave_drafts=any(r.get("show_leave_drafts") for r in results),
            leave_draft_id=next(
                (r.get("leave_draft_id") for r in reversed(results) if r.get("leave_draft_id")),
                None,
            ),
        )
        return {"results": results, "entity_records": entity_records, "answer": answer.model_dump()}

    builder = StateGraph(RAGState)
    for name, node in [
        ("finish_task", finish_task),
        ("understand_request", understand_request),
        ("prepare", prepare_query),
        ("rewrite_query", rewrite_search),
        ("review_evidence", review_evidence),
        ("leave_prepare", leave_prepare),
        ("leave_execute", leave_execute),
        ("team_read", team_read),
        ("jira_read", jira_read),
        ("github_read", github_read),
        ("tool_generate", tool_generate),
        ("tool_validate", tool_validate),
        ("conversation_generate", conversation_generate),
        ("conversation_validate", conversation_validate),
        ("retrieve", retrieve),
        ("rerank", rank),
        ("context", context),
        ("generate", generate),
        ("validate", validate),
    ]:

        def guarded(state, run=node, node_name=name):
            try:
                return run(state)
            except AgentError as error:
                if len(state.get("tasks", [])) < 2 or node_name == "finish_task":
                    raise
                return {
                    "answer": stop_answer(
                        state, unavailable_text(state.get("prepared", {}).get("intent"))
                    ),
                    "task_error": {"code": error.code, "retryable": error.retryable},
                }

        # Each failed subtask goes through the same durable finalization path.
        builder.add_node(name, guarded)
    builder.add_edge(START, "understand_request")
    builder.add_conditional_edges(
        "understand_request",
        lambda s: (
            "finish_task"
            if s.get("answer")
            else "leave_execute"
            if s.get("trusted_leave")
            else "github_read"
            if s.get("prepared", {}).get("intent") == "github"
            else "prepare"
        ),
        {name: name for name in ("finish_task", "prepare", "leave_execute", "github_read")},
    )

    def route(state):
        if state.get("answer"):
            return "finish_task"
        return {
            "conversation": "review_evidence",
            "team": "team_read",
            "jira": "jira_read",
            "github": "github_read",
            "leave": "leave_prepare",
        }.get(state["prepared"].get("intent"), "rewrite_query")

    builder.add_conditional_edges(
        "prepare",
        route,
        {
            name: name
            for name in (
                "finish_task",
                "review_evidence",
                "team_read",
                "jira_read",
                "github_read",
                "leave_prepare",
                "rewrite_query",
            )
        },
    )
    builder.add_conditional_edges(
        "leave_prepare",
        lambda s: "finish_task" if s.get("answer") else "leave_execute",
        {"finish_task": "finish_task", "leave_execute": "leave_execute"},
    )
    builder.add_conditional_edges(
        "leave_execute",
        lambda s: "finish_task" if s.get("answer") else "review_evidence",
        {"finish_task": "finish_task", "review_evidence": "review_evidence"},
    )
    builder.add_conditional_edges(
        "rewrite_query",
        lambda s: "finish_task" if s.get("answer") else "retrieve",
        {"finish_task": "finish_task", "retrieve": "retrieve"},
    )
    builder.add_conditional_edges(
        "team_read",
        lambda s: "finish_task" if s.get("answer") else "review_evidence",
        {"finish_task": "finish_task", "review_evidence": "review_evidence"},
    )
    builder.add_conditional_edges(
        "jira_read",
        lambda s: "finish_task" if s.get("answer") else "review_evidence",
        {"finish_task": "finish_task", "review_evidence": "review_evidence"},
    )
    builder.add_edge("github_read", "finish_task")
    builder.add_conditional_edges(
        "review_evidence",
        after_review,
        {
            name: name
            for name in (
                "finish_task",
                "prepare",
                "generate",
                "conversation_generate",
                "tool_generate",
            )
        },
    )
    builder.add_conditional_edges(
        "tool_generate",
        lambda s: "finish_task" if s.get("answer") else "tool_validate",
        {"finish_task": "finish_task", "tool_validate": "tool_validate"},
    )
    builder.add_edge("tool_validate", "finish_task")
    builder.add_conditional_edges(
        "conversation_generate",
        lambda s: "finish_task" if s.get("answer") else "conversation_validate",
        {"finish_task": "finish_task", "conversation_validate": "conversation_validate"},
    )
    builder.add_edge("conversation_validate", "finish_task")
    builder.add_conditional_edges(
        "retrieve",
        lambda s: "finish_task" if s.get("answer") else "rerank",
        {"finish_task": "finish_task", "rerank": "rerank"},
    )
    builder.add_conditional_edges(
        "rerank",
        lambda s: "finish_task" if s.get("answer") else "context",
        {"finish_task": "finish_task", "context": "context"},
    )
    builder.add_conditional_edges(
        "context",
        lambda s: "finish_task" if s.get("answer") else "review_evidence",
        {"finish_task": "finish_task", "review_evidence": "review_evidence"},
    )
    builder.add_conditional_edges(
        "generate",
        lambda s: "finish_task" if s.get("answer") else "validate",
        {"finish_task": "finish_task", "validate": "validate"},
    )
    builder.add_edge("validate", "finish_task")
    builder.add_conditional_edges(
        "finish_task",
        lambda s: "prepare" if not s.get("answer") else END,
        {"prepare": "prepare", END: END},
    )
    # Each invocation completes exactly one node. Its output is durable before we inspect stop.
    return builder.compile(checkpointer=checkpointer, interrupt_after="*")


def drive_graph(
    graph, thread_id: str, question: str, history: list[HistoryMessage], should_pause=lambda: False
) -> AgentAnswer | None:
    config: Any = {"configurable": {"thread_id": thread_id}}
    snapshot = graph.get_state(config)
    payload = (
        None
        if snapshot.values
        else {"question": question, "history": [h.model_dump() for h in history]}
    )
    if snapshot.values and not snapshot.next:
        return AgentAnswer(**snapshot.values["answer"])
    while True:
        if should_pause():
            return None
        graph.invoke(payload, config, durability="sync")
        payload = None
        snapshot = graph.get_state(config)
        if not snapshot.next:
            return AgentAnswer(**snapshot.values["answer"])

"""Checkpointable RAG. State contains only JSON-compatible values."""

import logging
from dataclasses import asdict
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from agent.clients.llm import parse_json_content
from agent.conversation import history_records, validate_conversation
from agent.leave_flow import run_leave
from agent.leave_preparation import prepare_leave
from agent.prompts import ANSWER_PROMPT, CONVERSATION_PROMPT, TOOL_ANSWER_PROMPT
from agent.routing import INTENT_TOOLS, assess_evidence, understand
from agent.schemas import (
    AgentAnswer,
    AgentSource,
    Deadline,
    EvidenceReview,
    GenerationResult,
    HistoryMessage,
    JiraRequest,
    LeaveRequest,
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

logger = logging.getLogger(__name__)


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
            from agent.schemas import PreparedQuery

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
        task = understand(
            state["question"],
            history,
            agent.llm,
            cfg,
            deadline,
            runtime={"saved_draft": active["payload"]} if active else None,
        )
        update = {
            "history": [h.model_dump() for h in history],
            "task": task.model_dump(),
            "attempted_tools": [],
            "reselections": 0,
        }
        if task.needs_clarification:
            update["answer"] = AgentAnswer(
                content=task.clarification, status="needs_clarification", sources=[]
            ).model_dump()
        return update

    def current_question(state):
        return state.get("task", {}).get("question", state["question"])

    def stop_answer(state, content, status="insufficient_context"):
        intent = state.get("prepared", {}).get("intent", "documents")
        basis = "tools" if intent in {"team", "jira", "leave"} else intent
        return AgentAnswer(content=content, status=status, sources=[], basis=basis).model_dump()

    def prepare_query(state):
        history = select_history([HistoryMessage(**h) for h in state["history"]], cfg)
        attempted = state.get("attempted_tools", [])
        prepared = prepare(
            current_question(state),
            history,
            agent.llm,
            cfg,
            deadline,
            task=state.get("task"),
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
        if prepared.needs_clarification:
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
            return END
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
            state["question"],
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

    def team_read(state):
        return {"tool_records": read_team(agent, deadline)}

    def jira_read(state):
        return {
            "tool_records": read_jira(
                agent, JiraRequest(**state["prepared"].get("jira", {})), deadline
            )
        }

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

    builder = StateGraph(RAGState)
    for name, node in [
        ("understand_request", understand_request),
        ("prepare", prepare_query),
        ("rewrite_query", rewrite_search),
        ("review_evidence", review_evidence),
        ("leave_prepare", leave_prepare),
        ("leave_execute", leave_execute),
        ("team_read", team_read),
        ("jira_read", jira_read),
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
        builder.add_node(name, node)
    builder.add_edge(START, "understand_request")
    builder.add_conditional_edges(
        "understand_request",
        lambda s: (
            END if s.get("answer") else ("leave_execute" if s.get("trusted_leave") else "prepare")
        ),
        {END: END, "prepare": "prepare", "leave_execute": "leave_execute"},
    )

    def route(state):
        if state.get("answer"):
            return END
        return {
            "conversation": "review_evidence",
            "team": "team_read",
            "jira": "jira_read",
            "leave": "leave_prepare",
        }.get(state["prepared"].get("intent"), "rewrite_query")

    builder.add_conditional_edges(
        "prepare",
        route,
        {
            name: name
            for name in (
                END,
                "review_evidence",
                "team_read",
                "jira_read",
                "leave_prepare",
                "rewrite_query",
            )
        },
    )
    builder.add_conditional_edges(
        "leave_prepare",
        lambda s: END if s.get("answer") else "leave_execute",
        {END: END, "leave_execute": "leave_execute"},
    )
    builder.add_conditional_edges(
        "leave_execute",
        lambda s: END if s.get("answer") else "review_evidence",
        {END: END, "review_evidence": "review_evidence"},
    )
    builder.add_edge("rewrite_query", "retrieve")
    builder.add_edge("team_read", "review_evidence")
    builder.add_edge("jira_read", "review_evidence")
    builder.add_conditional_edges(
        "review_evidence",
        after_review,
        {
            name: name
            for name in (END, "prepare", "generate", "conversation_generate", "tool_generate")
        },
    )
    builder.add_edge("tool_generate", "tool_validate")
    builder.add_edge("tool_validate", END)
    builder.add_conditional_edges(
        "conversation_generate",
        lambda s: END if s.get("answer") else "conversation_validate",
        {END: END, "conversation_validate": "conversation_validate"},
    )
    builder.add_edge("conversation_validate", END)
    builder.add_edge("retrieve", "rerank")
    builder.add_edge("rerank", "context")
    builder.add_edge("context", "review_evidence")
    builder.add_edge("generate", "validate")
    builder.add_edge("validate", END)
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

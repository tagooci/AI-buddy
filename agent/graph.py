"""Checkpointable RAG. State contains only JSON-compatible values."""

from dataclasses import asdict
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from agent.clients.llm import parse_json_content
from agent.conversation import history_records, validate_conversation
from agent.leave_flow import leave_type_choices, run_leave
from agent.prompts import ANSWER_PROMPT, CONVERSATION_PROMPT, TOOL_ANSWER_PROMPT
from agent.schemas import (
    AgentAnswer,
    AgentSource,
    Deadline,
    GenerationResult,
    HistoryMessage,
    JiraRequest,
    LeaveRequest,
    SearchCandidate,
)
from agent.search.context import build_context
from agent.search.fusion import fuse
from agent.search.lexical import search as lexical_search
from agent.search.query import prepare, select_history
from agent.search.rerank import rerank
from agent.search.semantic import ensure_index
from agent.search.semantic import search as semantic_search
from agent.tool_results import missing_jira_argument, read_jira, read_team, validate_tool_answer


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
    tool_records: list[dict]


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

    def prepare_query(state):
        history = select_history([HistoryMessage(**h) for h in state["history"]], cfg)
        prepared = prepare(
            state["question"],
            history,
            agent.llm,
            cfg,
            deadline,
            (lambda: agent.jira_factory(deadline).client.myself())
            if agent.jira_factory is not None
            else None,
        )
        update = {"history": [h.model_dump() for h in history], "prepared": prepared.model_dump()}
        missing = missing_jira_argument(prepared.jira) if prepared.intent == "jira" else None
        if missing:
            return {
                **update,
                "answer": AgentAnswer(
                    content=missing, status="needs_clarification", sources=[], basis="tools"
                ).model_dump(),
            }
        if (
            prepared.needs_clarification
            and prepared.intent == "leave"
            and prepared.leave.action == "draft"
        ):
            options = leave_type_choices(agent, deadline)
            if prepared.leave.kind.casefold().strip() not in {
                v for o in options for v in (o.label.casefold(), o.id)
            } or any(
                w in prepared.clarification.casefold()
                for w in ("тип", "вид отсутствия", "вид отпуска")
            ):
                prepared.clarification += "\n\nДоступные виды отсутствия:\n" + "\n".join(
                    "- " + o.label for o in options
                )
        if prepared.needs_clarification:
            update["answer"] = AgentAnswer(
                content=(
                    "Для заявки на отсутствие: " + prepared.clarification
                    if prepared.intent == "leave"
                    else prepared.clarification
                ),
                status="needs_clarification",
                sources=[],
                basis="tools" if prepared.intent == "leave" else "documents",
            ).model_dump()
        return update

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
            {"question": state["question"], "HISTORY": history_records(state["history"])},
            GenerationResult,
            deadline,
        )
        return {"raw": result.model_dump()}

    def conversation_validate(state):
        deadline.remaining()
        return {"answer": validate_conversation(state["raw"], state["history"]).model_dump()}

    def team_read(state):
        return {"tool_records": read_team(agent, deadline)}

    def jira_read(state):
        return {
            "tool_records": read_jira(
                agent, JiraRequest(**state["prepared"].get("jira", {})), deadline
            )
        }

    def leave_execute(state):
        result = run_leave(agent, LeaveRequest(**state["prepared"]["leave"]), deadline)
        if isinstance(result, AgentAnswer):
            return {"answer": result.model_dump()}
        return {"tool_records": result}

    def tool_generate(state):
        result = agent.llm.structured(
            TOOL_ANSWER_PROMPT,
            {
                "question": state["question"],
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
            dict.fromkeys([state["question"].strip()[:2000], state["prepared"]["query"].strip()])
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
        if not records:
            update["answer"] = AgentAnswer(
                content="В доступных материалах не найдено достаточно "
                "информации для ответа. Уточните вопрос или обратитесь к наставнику.",
                status="insufficient_context",
                sources=[],
            ).model_dump()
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
                    {"question": state["question"], "SOURCES": state["records"]}, ensure_ascii=False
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
        ("prepare", prepare_query),
        ("team_read", team_read),
        ("jira_read", jira_read),
        ("leave_execute", leave_execute),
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
    builder.add_edge(START, "prepare")

    def route(state):
        if "answer" in state:
            return END
        return {
            "conversation": "conversation_generate",
            "team": "team_read",
            "jira": "jira_read",
            "leave": "leave_execute",
        }.get(state["prepared"].get("intent"), "retrieve")

    builder.add_conditional_edges(
        "prepare",
        route,
        {
            name: name
            for name in (
                END,
                "conversation_generate",
                "team_read",
                "jira_read",
                "leave_execute",
                "retrieve",
            )
        },
    )
    builder.add_conditional_edges(
        "leave_execute",
        lambda s: END if "answer" in s else "tool_generate",
        {END: END, "tool_generate": "tool_generate"},
    )
    builder.add_edge("team_read", "tool_generate")
    builder.add_edge("jira_read", "tool_generate")
    builder.add_edge("tool_generate", "tool_validate")
    builder.add_edge("tool_validate", END)
    builder.add_conditional_edges(
        "conversation_generate",
        lambda s: END if "answer" in s else "conversation_validate",
        {END: END, "conversation_validate": "conversation_validate"},
    )
    builder.add_edge("conversation_validate", END)
    builder.add_edge("retrieve", "rerank")
    builder.add_edge("rerank", "context")
    builder.add_conditional_edges(
        "context",
        lambda s: END if "answer" in s else "generate",
        {END: END, "generate": "generate"},
    )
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

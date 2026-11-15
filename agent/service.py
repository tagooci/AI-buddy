"""Public RAG adapter and validation of model-generated source references."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import ValidationError

from agent.clients.embeddings import EmbeddingClient
from agent.clients.llm import LLMClient
from agent.config import AgentConfig, connection_factory
from agent.execution import MAX_ANSWER_SECONDS
from agent.schemas import (
    AgentAnswer,
    AgentError,
    AgentSource,
    ConnectionFactory,
    Deadline,
    GenerationResult,
    HistoryMessage,
)


class Agent:
    def __init__(
        self,
        config: AgentConfig,
        *,
        connect: ConnectionFactory | None = None,
        llm: LLMClient | None = None,
        embeddings: EmbeddingClient | None = None,
        user_id: UUID | None = None,
        team_session_factory: Callable | None = None,
        jira_factory: Callable | None = None,
        github_reader: Callable | None = None,
        leave_store=None,
        trusted_leave_action: dict | None = None,
        operation_id: UUID | None = None,
        dialogue_context: dict | None = None,
    ) -> None:
        self.dialogue_context = dialogue_context or {}
        self.trusted_leave_action = trusted_leave_action
        self.leave_store = leave_store
        self.operation_id = operation_id
        self.user_id = user_id
        self.team_session_factory = team_session_factory
        self.jira_factory = jira_factory
        self.github_reader = github_reader
        self.config = config
        self.connect = connect or connection_factory(config)
        self.llm = llm or LLMClient(config)
        self.embeddings = embeddings or EmbeddingClient(config)

    def answer(
        self,
        question: str,
        history: list[HistoryMessage],
    ) -> AgentAnswer:
        from uuid import uuid4

        from langgraph.checkpoint.memory import InMemorySaver

        from agent.graph import build_graph, drive_graph

        graph = build_graph(self, InMemorySaver(), Deadline.after(min(self.config.answer_timeout, MAX_ANSWER_SECONDS)))
        return drive_graph(graph, str(uuid4()), question, history)

    @staticmethod
    def _validate(raw: dict[str, Any], source_map: dict[str, AgentSource]) -> AgentAnswer:
        try:
            result = GenerationResult.model_validate(raw)
            content = result.content.strip()
            if not content or "\x00" in content:
                raise ValueError("Invalid answer text")
            content.encode("utf-8")
            ids = list(dict.fromkeys(result.source_ids))
            if any(source_id not in source_map for source_id in ids):
                raise ValueError("Unknown source reference")
            if result.status == "answered" and not ids:
                raise ValueError("An answered response must cite sources")
            # URLs are rendered by the application from validated snapshots, not model output.
            if re.search(r"https?://", content, flags=re.IGNORECASE):
                raise ValueError("Model-generated URLs are not permitted")
            sources = [source_map[source_id] for source_id in ids]
            for source in sources:
                url = urlsplit(source.url)
                web_source = url.scheme in {"http", "https"} and bool(url.hostname)
                local_source = url.scheme == "file" and not url.netloc and url.path.startswith("/")
                if not (web_source or local_source):
                    raise ValueError("Invalid source URL")
                if any(
                    not value.strip() or "\x00" in value for value in source.model_dump().values()
                ):
                    raise ValueError("Invalid source snapshot")
            return AgentAnswer(content=content, status=result.status, sources=sources)
        except (ValueError, TypeError, ValidationError) as error:
            raise AgentError(
                "INVALID_AGENT_RESPONSE", "Ответ не подтверждён корректными источниками."
            ) from error


def answer(question: str, history: list[HistoryMessage]) -> AgentAnswer:
    """Public application adapter. Explicit Agent construction allows dependency injection."""
    return Agent(AgentConfig.from_env()).answer(question, history)

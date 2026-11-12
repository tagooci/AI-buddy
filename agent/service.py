"""Plain Python RAG pipeline; no Flask application context or LangGraph runtime."""

from __future__ import annotations

import json
import logging
import re
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from agent.clients.embeddings import EmbeddingClient
from agent.clients.llm import LLMClient, parse_json_content
from agent.config import AgentConfig, connection_factory
from agent.prompts import ANSWER_PROMPT
from agent.schemas import (
    AgentAnswer,
    AgentError,
    AgentSource,
    ConnectionFactory,
    Deadline,
    GenerationResult,
    HistoryMessage,
)
from agent.search.context import build_context
from agent.search.fusion import fuse
from agent.search.lexical import search as lexical_search
from agent.search.query import prepare, select_history
from agent.search.rerank import rerank
from agent.search.semantic import ensure_index
from agent.search.semantic import search as semantic_search

logger = logging.getLogger(__name__)


class Agent:
    def __init__(
        self,
        config: AgentConfig,
        *,
        connect: ConnectionFactory | None = None,
        llm: LLMClient | None = None,
        embeddings: EmbeddingClient | None = None,
    ) -> None:
        self.config = config
        self.connect = connect or connection_factory(config)
        self.llm = llm or LLMClient(config)
        self.embeddings = embeddings or EmbeddingClient(config)

    def answer(
        self,
        question: str,
        history: list[HistoryMessage],
    ) -> AgentAnswer:
        started = monotonic()
        deadline = Deadline.after(self.config.answer_timeout)
        history = select_history(history, self.config)
        prepared = prepare(question, history, self.llm, self.config, deadline)
        if prepared.needs_clarification:
            return AgentAnswer(
                content=prepared.clarification, status="needs_clarification", sources=[]
            )
        ensure_index(self.connect, self.config, deadline)
        # Retain the original question; a rewriting mistake must not erase exact terms.
        queries = list(dict.fromkeys([question.strip()[:2000], prepared.query.strip()]))[
            : self.config.max_search_queries
        ]
        rankings = []
        vectors = self.embeddings.embed(queries, deadline)
        for query, vector in zip(queries, vectors, strict=True):
            rankings.append(lexical_search(query, self.connect, self.config, deadline))
            rankings.append(semantic_search(vector, self.connect, self.config, deadline))
        candidates = fuse(rankings, k=self.config.rrf_k, limit=self.config.rerank_limit)
        retrieval_finished = monotonic()
        selected = rerank(prepared.query, candidates, self.config, deadline)
        rerank_finished = monotonic()
        records, source_map = build_context(selected, self.connect, self.config, deadline)
        if not records:
            return AgentAnswer(
                content="В доступных материалах не найдено достаточно "
                "информации для ответа. Уточните вопрос или обратитесь к наставнику.",
                status="insufficient_context",
                sources=[],
            )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": ANSWER_PROMPT
                + "\nJSON schema:\n"
                + json.dumps(GenerationResult.model_json_schema(), ensure_ascii=False),
            },
            *[item.model_dump() for item in history],
            {
                "role": "user",
                "content": json.dumps(
                    {"question": question, "SOURCES": records},
                    ensure_ascii=False,
                ),
            },
        ]
        message = self.llm.chat(messages, deadline, response_schema=GenerationResult)
        raw = parse_json_content(message.get("content"))
        answer = self._validate(raw, source_map)
        deadline.remaining()
        logger.info(
            "agent completed status=%s candidates=%d sources=%d "
            "retrieval_ms=%.0f rerank_ms=%.0f total_ms=%.0f",
            answer.status,
            len(candidates),
            len(answer.sources),
            (retrieval_finished - started) * 1000,
            (rerank_finished - retrieval_finished) * 1000,
            (monotonic() - started) * 1000,
        )
        return answer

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

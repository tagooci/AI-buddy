"""Explicit environment configuration; importing this module has no side effects."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit

from agent.schemas import AgentError, ConnectionFactory

_PROFILE_SETTINGS = {
    "rerank_enabled": bool,
    "rerank_timeout": float,
    "tool_timeout": float,
    "search_timeout": float,
    "rerank_model": str,
    "rerank_device": str,
    "rerank_batch_size": int,
    "candidates_per_search": int,
    "rerank_limit": int,
    "context_chunks": int,
    "context_max_chars": int,
    "request_timeout": float,
    "answer_timeout": float,
}


def _load_profile() -> dict:
    name = os.getenv("AGENT_PROFILE", "").strip() or "medium"
    if name not in {"weak", "medium"}:
        raise ValueError("AGENT_PROFILE must be weak or medium.")
    path = Path(__file__).with_name("profiles") / f"{name}.json"
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not read agent profile {name}: {error}") from error
    if not isinstance(profile, dict):
        raise ValueError(f"Agent profile {name} must be a JSON object.")
    for key, value in profile.items():
        expected = _PROFILE_SETTINGS.get(key)
        types = (int, float) if expected is float else (expected,)
        if type(value) not in types:
            raise ValueError(f"Invalid setting {key!r} in agent profile {name}.")
    return profile


@dataclass(frozen=True)
class AgentConfig:
    database_url: str = field(repr=False)
    llm_base_url: str
    llm_model: str
    embedding_base_url: str
    embedding_model: str
    embedding_dimensions: int
    llm_api_key: str = field(default="", repr=False)
    embedding_api_key: str = field(default="", repr=False)
    structured_outputs: bool = True
    llm_reasoning_effort: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_device: str = ""
    rerank_batch_size: int = 8
    rerank_max_length: int = 512
    tool_timeout: float = 15.0
    search_timeout: float = 12.0
    rerank_timeout: float = 8.0
    rerank_enabled: bool = True
    query_rewrite_enabled: bool = True
    request_timeout: float = 30.0
    answer_timeout: float = 90.0
    ingestion_timeout: float = 600.0
    history_limit: int = 20
    history_max_chars: int = 16000
    query_max_chars: int = 8000
    candidates_per_search: int = 20
    rerank_limit: int = 20
    context_chunks: int = 6
    context_max_chars: int = 18000
    parent_max_chars: int = 4500
    chunk_max_chars: int = 2400
    embedding_batch_size: int = 16
    # A reranker score is not a probability. Calibrate this against your own questions.
    min_rerank_score: float = 0.0
    rrf_k: int = 60
    max_search_queries: int = 2
    llm_max_tokens: int = 1800
    # Must match indexing and query-time FTS configuration.
    text_search_config: str = "russian"
    # Empty means all indexed documents; optionally restrict retrieval to a URL prefix.
    source_url_prefix: str = ""

    def __post_init__(self) -> None:
        for name in ("llm_base_url", "embedding_base_url"):
            value = urlsplit(getattr(self, name))
            if value.scheme not in {"http", "https"} or not value.hostname:
                raise ValueError(f"{name} must be an absolute HTTP(S) URL.")
            if value.username or value.password or value.query or value.fragment:
                raise ValueError(f"{name} must not contain credentials, query or fragment.")
        if not self.database_url or not self.llm_model or not self.embedding_model:
            raise ValueError("Database URL, LLM model and embedding model are required.")
        for name in (
            "embedding_dimensions",
            "request_timeout",
            "answer_timeout",
            "ingestion_timeout",
            "history_limit",
            "history_max_chars",
            "query_max_chars",
            "candidates_per_search",
            "rerank_limit",
            "rerank_timeout",
            "tool_timeout",
            "search_timeout",
            "rerank_batch_size",
            "rerank_max_length",
            "context_chunks",
            "context_max_chars",
            "parent_max_chars",
            "chunk_max_chars",
            "embedding_batch_size",
            "rrf_k",
            "max_search_queries",
            "llm_max_tokens",
        ):
            if not isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive.")
        if not 0 <= self.min_rerank_score <= 1:
            raise ValueError("min_rerank_score must be between 0 and 1.")
        if self.rerank_enabled and not self.rerank_model.strip():
            raise ValueError("rerank_model must not be empty when reranking is enabled.")
        if self.llm_reasoning_effort not in {"", "none", "minimal", "low", "medium", "high", "max"}:
            raise ValueError("Unsupported llm_reasoning_effort.")
        if self.text_search_config not in {"russian", "english", "simple"}:
            raise ValueError("Unsupported text search configuration.")

    @classmethod
    def from_env(cls) -> AgentConfig:
        def required(name: str) -> str:
            value = os.getenv(name, "").strip()
            if not value:
                raise ValueError(f"Set {name} before starting the agent.")
            return value

        def boolean(name: str, default: bool) -> bool:
            value = os.getenv(name, str(default)).lower().strip()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{name} must be true or false.")
            return value in {"true", "1"}

        try:
            from app.config import get_config

            profile = _load_profile()
            database_url = get_config()["DATABASE_URL"]
            if not isinstance(database_url, str):
                database_url = database_url.render_as_string(hide_password=False)
            base = required("AGENT_LLM_BASE_URL").rstrip("/")
            return cls(
                database_url=database_url,
                llm_base_url=base,
                llm_model=required("AGENT_LLM_MODEL"),
                llm_api_key=os.getenv("AGENT_LLM_API_KEY", ""),
                structured_outputs=boolean("AGENT_STRUCTURED_OUTPUTS", True),
                llm_reasoning_effort=os.getenv("AGENT_LLM_REASONING_EFFORT", ""),
                embedding_base_url=(os.getenv("AGENT_EMBEDDING_BASE_URL") or base).rstrip("/"),
                embedding_model=required("AGENT_EMBEDDING_MODEL"),
                embedding_dimensions=int(required("AGENT_EMBEDDING_DIMENSIONS")),
                embedding_api_key=os.getenv(
                    "AGENT_EMBEDDING_API_KEY", os.getenv("AGENT_LLM_API_KEY", "")
                ),
                rerank_model=os.getenv("AGENT_RERANK_MODEL")
                or profile.get("rerank_model", "BAAI/bge-reranker-v2-m3"),
                rerank_device=os.getenv("AGENT_RERANK_DEVICE", profile.get("rerank_device", "")),
                rerank_batch_size=int(
                    os.getenv("AGENT_RERANK_BATCH_SIZE", str(profile.get("rerank_batch_size", 8)))
                ),
                rerank_max_length=int(os.getenv("AGENT_RERANK_MAX_LENGTH", "512")),
                tool_timeout=float(os.getenv(
                    "AGENT_TOOL_TIMEOUT", str(profile.get("tool_timeout", 15))
                )),
                search_timeout=float(os.getenv(
                    "AGENT_SEARCH_TIMEOUT", str(profile.get("search_timeout", 12))
                )),
                rerank_timeout=float(os.getenv(
                    "AGENT_RERANK_TIMEOUT", str(profile.get("rerank_timeout", 8))
                )),
                rerank_enabled=boolean("AGENT_RERANK_ENABLED", profile.get("rerank_enabled", True)),
                query_rewrite_enabled=boolean("AGENT_QUERY_REWRITE_ENABLED", True),
                request_timeout=float(
                    os.getenv("AGENT_REQUEST_TIMEOUT", str(profile.get("request_timeout", 30)))
                ),
                answer_timeout=float(
                    os.getenv("AGENT_ANSWER_TIMEOUT", str(profile.get("answer_timeout", 90)))
                ),
                ingestion_timeout=float(os.getenv("AGENT_INGESTION_TIMEOUT", "600")),
                history_limit=int(os.getenv("AGENT_HISTORY_LIMIT") or "20"),
                history_max_chars=int(os.getenv("AGENT_HISTORY_MAX_CHARS", "16000")),
                query_max_chars=int(os.getenv("AGENT_QUERY_MAX_CHARS", "8000")),
                candidates_per_search=int(
                    os.getenv("AGENT_SEARCH_LIMIT", str(profile.get("candidates_per_search", 20)))
                ),
                rerank_limit=int(
                    os.getenv("AGENT_RERANK_LIMIT", str(profile.get("rerank_limit", 20)))
                ),
                context_chunks=int(
                    os.getenv("AGENT_CONTEXT_CHUNKS", str(profile.get("context_chunks", 6)))
                ),
                context_max_chars=int(
                    os.getenv(
                        "AGENT_CONTEXT_MAX_CHARS", str(profile.get("context_max_chars", 18000))
                    )
                ),
                parent_max_chars=int(os.getenv("AGENT_PARENT_MAX_CHARS", "4500")),
                chunk_max_chars=int(os.getenv("AGENT_CHUNK_MAX_CHARS", "2400")),
                embedding_batch_size=int(os.getenv("AGENT_EMBEDDING_BATCH_SIZE", "16")),
                min_rerank_score=float(os.getenv("AGENT_MIN_RERANK_SCORE", "0")),
                rrf_k=int(os.getenv("AGENT_RRF_K", "60")),
                max_search_queries=int(os.getenv("AGENT_MAX_SEARCH_QUERIES", "2")),
                llm_max_tokens=int(os.getenv("AGENT_LLM_MAX_TOKENS", "1800")),
                text_search_config=os.getenv("AGENT_TEXT_SEARCH_CONFIG", "russian"),
                source_url_prefix=os.getenv("AGENT_SOURCE_URL_PREFIX", ""),
            )
        except (ValueError, RuntimeError) as error:
            raise AgentError("AGENT_CONFIGURATION_ERROR", str(error)) from error


@lru_cache(maxsize=8)
def _database_engine(database_url: str):
    from sqlalchemy import create_engine

    url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(
        url, pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 5}
    )


def connection_factory(config: AgentConfig) -> ConnectionFactory:
    """Independent SQLAlchemy transactions, without Flask's scoped session."""
    return _database_engine(config.database_url).begin

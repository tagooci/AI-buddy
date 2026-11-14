import os

from agent.config import AgentConfig


def test_profiles_keep_environment_override_priority(monkeypatch):
    for key in os.environ:
        if key.startswith("AGENT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    for key, value in {
        "AGENT_LLM_BASE_URL": "http://localhost/v1",
        "AGENT_LLM_MODEL": "test",
        "AGENT_EMBEDDING_BASE_URL": "http://localhost/v1",
        "AGENT_EMBEDDING_MODEL": "test",
        "AGENT_EMBEDDING_DIMENSIONS": "2",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AGENT_PROFILE", "weak")
    assert AgentConfig.from_env().rerank_enabled is False
    monkeypatch.setenv("AGENT_PROFILE", "medium")
    assert AgentConfig.from_env().rerank_enabled is True
    monkeypatch.setenv("AGENT_RERANK_ENABLED", "false")
    monkeypatch.setenv("AGENT_TOOL_TIMEOUT", "7")
    monkeypatch.setenv("AGENT_SEARCH_TIMEOUT", "9")
    monkeypatch.setenv("AGENT_RERANK_TIMEOUT", "3")
    monkeypatch.setenv("AGENT_CONTEXT_CHUNKS", "5")
    config = AgentConfig.from_env()
    assert config.rerank_enabled is False
    assert (config.tool_timeout, config.search_timeout, config.rerank_timeout) == (7, 9, 3)
    assert config.context_chunks == 5

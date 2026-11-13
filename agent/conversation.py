"""Conversation recall cites bounded history messages, independently of document RAG."""

import re

from pydantic import ValidationError

from agent.schemas import AgentAnswer, AgentError, GenerationResult


def history_records(history: list[dict]) -> list[dict]:
    return [{"id": f"H{i}", **message} for i, message in enumerate(history, 1)]


def validate_conversation(raw: dict, history: list[dict]) -> AgentAnswer:
    try:
        result = GenerationResult.model_validate(raw)
        content = result.content.strip()
        if not content or "\x00" in content or re.search(r"https?://", content, re.IGNORECASE):
            raise ValueError("Invalid conversation text")
        content.encode("utf-8")
        known = {record["id"] for record in history_records(history)}
        if any(ref not in known for ref in result.source_ids):
            raise ValueError("Unknown history message")
        if result.status == "answered" and not result.source_ids:
            raise ValueError("Conversation answer must reference history")
        return AgentAnswer(content=content, status=result.status, sources=[], basis="conversation")
    except (ValueError, TypeError, ValidationError) as error:
        raise AgentError(
            "INVALID_AGENT_RESPONSE", "Ответ не подтверждён сообщениями из истории."
        ) from error

"""Small OpenAI-compatible HTTP client, without an additional SDK dependency."""

from __future__ import annotations

import json
import logging
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, ValidationError

from agent.config import AgentConfig
from agent.schemas import AgentError, Deadline

logger = logging.getLogger(__name__)


def post_json(
    url: str,
    payload: dict[str, Any],
    api_key: str,
    deadline: Deadline,
    timeout: float,
    *,
    error_code: str = "MODEL_UNAVAILABLE",
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=deadline.remaining(timeout)) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise AgentError("INVALID_AGENT_RESPONSE", "Ответ модели слишком большой.")
        deadline.remaining()
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get("error"):
            raise AgentError("INVALID_AGENT_RESPONSE", "Модель вернула некорректный ответ.")
        return result
    except HTTPError as error:
        # Never expose provider bodies: they may echo credentials or private context.
        temporary = error.code in {408, 429, 500, 502, 503, 504}
        raise AgentError(
            error_code,
            f"Сервис модели вернул HTTP {error.code}.",
            retryable=temporary,
        ) from error
    except (TimeoutError, socket.timeout) as error:
        raise AgentError(
            "AGENT_TIMEOUT", "Сервис модели не ответил вовремя.", retryable=True
        ) from error
    except URLError as error:
        raise AgentError(error_code, "Сервис модели недоступен.", retryable=True) from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AgentError("INVALID_AGENT_RESPONSE", "Сервис модели вернул не JSON.") from error


def parse_json_content(content: object) -> dict[str, Any]:
    if not isinstance(content, str):
        raise AgentError("INVALID_AGENT_RESPONSE", "В ответе модели отсутствует текст.")
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
    try:
        result = json.loads(text)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, TypeError) as error:
        raise AgentError("INVALID_AGENT_RESPONSE", "Модель нарушила JSON-контракт.") from error


class LLMClient:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config

    def chat(
        self,
        messages: list[dict[str, Any]],
        deadline: Deadline,
        *,
        model: str | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model or self.config.llm_model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": self.config.llm_max_tokens,
        }
        if self.config.llm_reasoning_effort:
            payload["reasoning_effort"] = self.config.llm_reasoning_effort
        if response_schema is not None and self.config.structured_outputs:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "strict": True,
                    "schema": response_schema.model_json_schema(),
                },
            }
        raw = post_json(
            self.config.llm_base_url + "/chat/completions",
            payload,
            self.config.llm_api_key,
            deadline,
            self.config.request_timeout,
        )
        try:
            choice = raw["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise ValueError("Missing assistant message")
            finish_reason = choice.get("finish_reason")
            if finish_reason == "length":
                logger.warning(
                    "Chat response truncated model=%s max_tokens=%d content_chars=%d "
                    "reasoning_chars=%d",
                    payload["model"],
                    self.config.llm_max_tokens,
                    len(message.get("content") or ""),
                    len(message.get("reasoning_content") or ""),
                )
                raise AgentError(
                    "INVALID_AGENT_RESPONSE",
                    "Ответ модели оборван по лимиту токенов. Увеличьте лимит ответа "
                    "или отключите thinking у модели.",
                )
            if finish_reason == "content_filter" or message.get("refusal"):
                raise AgentError("INVALID_AGENT_RESPONSE", "Модель отказалась формировать ответ.")
            if message.get("tool_calls"):
                raise AgentError(
                    "INVALID_AGENT_RESPONSE", "Модель вернула вызов вместо текстового ответа."
                )
            if not isinstance(message.get("content"), str) or not message["content"].strip():
                logger.warning(
                    "Chat response empty model=%s finish_reason=%s", payload["model"], finish_reason
                )
                raise AgentError(
                    "INVALID_AGENT_RESPONSE",
                    "Модель не вернула текст ответа. Проверьте thinking и лимит генерации.",
                )
            return {"role": "assistant", "content": message["content"]}
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise AgentError("INVALID_AGENT_RESPONSE", "Некорректный ответ chat-модели.") from error

    def structured(
        self,
        system: str,
        payload: dict[str, Any],
        schema: type[BaseModel],
        deadline: Deadline,
        *,
        model: str | None = None,
    ) -> BaseModel:
        json_schema = schema.model_json_schema()
        # Log only schema-owned field names and error codes, never input/model values.
        field_names = set()

        def collect(node):
            if isinstance(node, dict):
                field_names.update(node.get("properties", {}))
                for child in node.values():
                    collect(child)
            elif isinstance(node, list):
                for child in node:
                    collect(child)

        collect(json_schema)
        messages = [
            {
                "role": "system",
                "content": system
                + "\nJSON schema:\n"
                + json.dumps(json_schema, ensure_ascii=False),
            },
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        for attempt in range(2):
            message = self.chat(messages, deadline, model=model, response_schema=schema)
            try:
                return schema.model_validate(parse_json_content(message.get("content")))
            except ValidationError as error:
                problems = [
                    {
                        "field": ".".join(
                            str(part) if part in field_names else "<unknown>"
                            for part in item["loc"]
                        ),
                        "type": item["type"],
                    }
                    for item in error.errors(include_input=False, include_url=False)[:10]
                ]
                failure = AgentError("INVALID_AGENT_RESPONSE", "Модель нарушила схему результата.")
            except AgentError as error:
                if error.code != "INVALID_AGENT_RESPONSE":
                    raise
                problems = [{"field": "<response>", "type": "invalid_json"}]
                failure = error
            logger.warning(
                "Structured response invalid schema=%s attempt=%d problems=%s",
                schema.__name__,
                attempt + 1,
                json.dumps(problems, ensure_ascii=False),
            )
            if attempt == 1:
                raise failure
            # Only extraction/generation is retried. This method performs no tool writes.
            deadline.remaining()
            messages.append(
                {
                    "role": "user",
                    "content": "Верни исправленный JSON для исходного запроса по той же схеме. "
                    "Не добавляй лишние поля. Не используй null вместо строки, числа, boolean "
                    "или объекта, если схема не разрешает null. Для неизвестных строковых "
                    "полей используй значение по умолчанию из схемы; факты не придумывай. "
                    "Ошибки предыдущего результата: " + json.dumps(problems, ensure_ascii=False),
                }
            )
        raise AssertionError("Unreachable")

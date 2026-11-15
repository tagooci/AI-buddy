import json
from dataclasses import replace
from email.message import Message
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from agent.clients import embeddings, llm
from agent.clients.jira import JiraClient, JiraConfig, JiraError
from agent.schemas import AgentError, Deadline, SearchQuery


def test_structured_chat_sends_schema_and_parses_provider_json(config, monkeypatch):
    post = Mock(
        return_value={
            "choices": [
                {"message": {"role": "assistant", "content": '{"query":"синтетический запрос"}'}}
            ],
        }
    )
    monkeypatch.setattr(llm, "post_json", post)
    result = llm.LLMClient(config).structured(
        "Сформулируйте запрос", {}, SearchQuery, Deadline.after(5)
    )
    assert result.query == "синтетический запрос"
    url, payload, *_ = post.call_args.args
    assert url.endswith("/chat/completions")
    assert payload["response_format"]["json_schema"]["schema"] == SearchQuery.model_json_schema()


@pytest.mark.parametrize(
    ("finish_reason", "fields"),
    [
        ("length", {"content": '{"query":'}),
        ("content_filter", {"content": ""}),
        ("stop", {"refusal": "fixture"}),
        ("stop", {"tool_calls": [{"name": "fixture"}]}),
        ("stop", {"content": " "}),
    ],
)
def test_invalid_chat_provider_response_is_rejected(config, monkeypatch, finish_reason, fields):
    monkeypatch.setattr(
        llm,
        "post_json",
        lambda *args: {
            "choices": [
                {"finish_reason": finish_reason, "message": {"role": "assistant", **fields}}
            ],
        },
    )
    with pytest.raises(AgentError) as failure:
        llm.LLMClient(config).chat([{"role": "user", "content": "Тест"}], Deadline.after(5))
    assert failure.value.code == "INVALID_AGENT_RESPONSE"


def test_embeddings_follow_input_order_across_batches(config, monkeypatch):
    post = Mock(
        side_effect=[
            {"data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]},
            {"data": [{"index": 0, "embedding": [1, 1]}]},
        ]
    )
    monkeypatch.setattr(embeddings, "post_json", post)
    client = embeddings.EmbeddingClient(replace(config, embedding_batch_size=2))
    assert client.embed(["a", "b", "c"], Deadline.after(5)) == [[1, 0], [0, 1], [1, 1]]
    assert [call.args[1]["input"] for call in post.call_args_list] == [["a", "b"], ["c"]]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"index": 0, "embedding": [1, 0]}, {"index": 0, "embedding": [0, 1]}],
        [{"index": 0, "embedding": [0, 0]}, {"index": 1, "embedding": [1, 0]}],
        [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [1, 0]}],
        [{"index": 0, "embedding": [float("inf"), 1]}, {"index": 1, "embedding": [1, 0]}],
    ],
)
def test_invalid_embedding_batch_fails_as_a_unit(config, monkeypatch, rows):
    monkeypatch.setattr(embeddings, "post_json", lambda *args, **kwargs: {"data": rows})
    with pytest.raises(AgentError) as failure:
        embeddings.EmbeddingClient(config).embed(["a", "b"], Deadline.after(5))
    assert failure.value.code == "SEARCH_UNAVAILABLE"


@pytest.fixture
def jira_config():
    return JiraConfig("https://jira.example.test", "fixture@example.test", "synthetic-token")


def test_jira_rate_limit_preserves_retry_after_and_hides_provider_body(jira_config):
    headers = Message()
    headers["Retry-After"] = "7"
    opener = Mock()
    opener.open.side_effect = HTTPError(
        jira_config.base_url, 429, "rate limit", headers, BytesIO(b"private fixture body")
    )
    with pytest.raises(JiraError) as failure:
        JiraClient(jira_config, opener=opener).myself()
    error = failure.value
    assert (error.code, error.retryable, error.retry_after_seconds) == (
        "JIRA_RATE_LIMITED",
        True,
        7,
    )
    assert "private fixture body" not in str(error)
    assert jira_config.api_token not in str(error)


@pytest.mark.parametrize(
    ("error", "code"),
    [(TimeoutError(), "JIRA_TIMEOUT"), (URLError("fixture offline"), "JIRA_UNAVAILABLE")],
)
def test_jira_network_failure_is_retryable(jira_config, error, code):
    opener = Mock()
    opener.open.side_effect = error
    with pytest.raises(JiraError) as failure:
        JiraClient(jira_config, opener=opener).myself()
    assert (failure.value.code, failure.value.retryable) == (code, True)


def test_jira_applies_current_budget_to_every_request(jira_config):
    opener = Mock()
    opener.open.side_effect = [
        BytesIO(json.dumps({"accountId": "fixture"}).encode()),
        BytesIO(json.dumps({"accountId": "fixture"}).encode()),
    ]
    budget = Mock(side_effect=[4.0, 1.0])
    client = JiraClient(jira_config, opener=opener, timeout_provider=budget)
    assert client.myself() == client.myself() == {"accountId": "fixture"}
    assert [call.kwargs["timeout"] for call in opener.open.call_args_list] == [4.0, 1.0]


@pytest.mark.parametrize(
    ("response", "code", "retryable"),
    [
        (b"invalid json", "INVALID_AGENT_RESPONSE", False),
        (b'{"error":"private fixture"}', "INVALID_AGENT_RESPONSE", False),
        (b"x" * (8 * 1024 * 1024 + 1), "INVALID_AGENT_RESPONSE", False),
        (TimeoutError(), "AGENT_TIMEOUT", True),
        (URLError("private fixture"), "MODEL_UNAVAILABLE", True),
        (
            HTTPError("https://model.example.test", 503, "private fixture", None, None),
            "MODEL_UNAVAILABLE",
            True,
        ),
    ],
)
def test_model_transport_maps_failures_without_exposing_provider_content(
    monkeypatch, response, code, retryable
):
    opener = (
        Mock(side_effect=response)
        if isinstance(response, Exception)
        else Mock(return_value=BytesIO(response))
    )
    monkeypatch.setattr(llm, "urlopen", opener)
    with pytest.raises(AgentError) as failure:
        llm.post_json(
            "https://model.example.test", {"input": "test"}, "fixture-token", Deadline.after(5), 2
        )
    assert (failure.value.code, failure.value.retryable) == (code, retryable)
    assert "private fixture" not in str(failure.value)
    request = opener.call_args.args[0]
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer fixture-token"


@pytest.mark.parametrize("invalid", ["bad JSON", '{"query":null}', '{"private fixture key":1}'])
def test_structured_retry_removes_model_values_from_diagnostics(
    config, monkeypatch, caplog, invalid
):
    client = llm.LLMClient(config)
    chat = Mock(
        side_effect=[{"content": invalid}, {"content": '```json\n{"query":"fixture"}\n```'}]
    )
    monkeypatch.setattr(client, "chat", chat)
    assert client.structured("Extract", {}, SearchQuery, Deadline.after(5)).query == "fixture"
    assert chat.call_count == 2
    assert "private fixture key" not in caplog.text
    assert "private fixture key" not in chat.call_args.args[0][-1]["content"]


def test_structured_retry_stops_after_second_invalid_response(config, monkeypatch):
    client = llm.LLMClient(config)
    chat = Mock(return_value={"content": "[]"})
    monkeypatch.setattr(client, "chat", chat)
    with pytest.raises(AgentError) as failure:
        client.structured("Extract", {}, SearchQuery, Deadline.after(5))
    assert failure.value.code == "INVALID_AGENT_RESPONSE"
    assert chat.call_count == 2

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.conversation import validate_conversation
from agent.graph import build_graph, drive_graph
from agent.schemas import AgentError, Deadline, GenerationResult, HistoryMessage, PreparedQuery
from agent.search.query import prepare
from agent.service import Agent
from app.services.answers import InvalidAnswerError, validate_answer
from contracts.agent import AgentAnswer


@pytest.fixture
def conversation_agent(semantic_model):
    config = AgentConfig(
        database_url="postgresql://unused",
        llm_base_url="http://localhost/v1",
        llm_model="test",
        embedding_base_url="http://localhost/v1",
        embedding_model="test",
        embedding_dimensions=2,
    )
    llm = SimpleNamespace(
        structured=Mock(
            return_value=GenerationResult(
                content="Ранее вы спрашивали о миссии Авито.", status="answered", source_ids=["H1"]
            )
        )
    )
    connect = Mock(side_effect=AssertionError("Conversation must not query search database"))
    embeddings = SimpleNamespace(embed=Mock(side_effect=AssertionError("No embeddings for recall")))
    agent = Agent(config, llm=llm, embeddings=embeddings, connect=connect)
    semantic_model(agent, "read_conversation")
    return agent


def test_recall_skips_retrieval_and_passes_application_validation(conversation_agent):
    agent = conversation_agent
    history = [
        HistoryMessage(role="user", content="Какая миссия Авито?"),
        HistoryMessage(role="assistant", content="Предыдущий ответ."),
    ]
    answer = agent.answer("что я спрашивал ранее", history)
    assert answer.status == "answered"
    assert answer.basis == "conversation"
    assert answer.sources == []
    assert validate_answer(answer) == answer
    agent.connect.assert_not_called()
    agent.embeddings.embed.assert_not_called()
    payload = agent.llm.structured.call_args.args[1]
    assert payload["HISTORY"][0] == {"id": "H1", "role": "user", "content": "Какая миссия Авито?"}


def test_empty_history_has_no_answer_generation_or_search_call(conversation_agent):
    agent = conversation_agent
    answer = agent.answer("Что я спрашивал ранее?", [])
    assert answer.status == "insufficient_context"
    assert answer.basis == "conversation"
    assert validate_answer(answer) == answer
    assert all(call.args[2] is not GenerationResult for call in agent.llm.structured.call_args_list)
    agent.connect.assert_not_called()


def test_history_route_can_resume_after_generation(conversation_agent):
    agent = conversation_agent
    history = [HistoryMessage(role="user", content="Какая миссия Авито?")]
    saver = InMemorySaver()
    graph = build_graph(agent, saver, Deadline.after(30))

    assert (
        drive_graph(
            graph,
            "recall",
            "что я спрашивал ранее",
            history,
            lambda: (
                graph.get_state({"configurable": {"thread_id": "recall"}}).next
                == ("conversation_validate",)
            ),
        )
        is None
    )
    assert graph.get_state({"configurable": {"thread_id": "recall"}}).next == (
        "conversation_validate",
    )
    graph = build_graph(agent, saver, Deadline.after(30))
    assert drive_graph(graph, "recall", "ignored", []).basis == "conversation"
    assert (
        sum(call.args[2] is GenerationResult for call in agent.llm.structured.call_args_list) == 1
    )


@pytest.mark.parametrize("references", [[], ["S1"], ["H9"]])
def test_history_answer_requires_real_message_references(references):
    with pytest.raises(AgentError):
        validate_conversation(
            {"content": "Answer", "status": "answered", "source_ids": references},
            [{"role": "user", "content": "Question"}],
        )


def test_document_answers_still_require_document_sources():
    with pytest.raises(InvalidAnswerError):
        validate_answer(AgentAnswer(content="Unsupported", status="answered", sources=[]))
    with pytest.raises(AgentError):
        Agent._validate({"content": "Unsupported", "status": "answered", "source_ids": []}, {})


def test_model_cannot_choose_answer_basis():
    with pytest.raises(AgentError):
        validate_conversation(
            {
                "content": "Answer",
                "status": "answered",
                "source_ids": ["H1"],
                "basis": "conversation",
            },
            [{"role": "user", "content": "Question"}],
        )


def test_nonliteral_recall_is_classified_in_existing_preparation_call(conversation_agent):
    agent = conversation_agent
    agent.llm.structured.return_value = PreparedQuery(
        query="Суммируй нашу переписку", intent="conversation"
    )
    result = prepare("Суммируй нашу переписку", [], agent.llm, agent.config, Deadline.after(30))
    assert result.intent == "conversation"
    assert agent.llm.structured.call_count == 1


def test_followup_remains_document_request(conversation_agent):
    agent = conversation_agent
    agent.llm.structured.return_value = PreparedQuery(query="Как получить доступ к VPN?")
    result = prepare(
        "А как его получить?",
        [HistoryMessage(role="user", content="Расскажи о VPN")],
        agent.llm,
        agent.config,
        Deadline.after(30),
    )
    assert result.intent == "documents"


def test_conversation_uses_only_bounded_history(conversation_agent):
    from dataclasses import replace

    agent = conversation_agent
    agent.config = replace(agent.config, history_limit=1)
    history = [
        HistoryMessage(role="user", content="Old"),
        HistoryMessage(role="user", content="Latest"),
    ]
    agent.answer("что я спрашивал ранее", history)
    assert agent.llm.structured.call_args.args[1]["HISTORY"] == [
        {"id": "H1", "role": "user", "content": "Latest"}
    ]

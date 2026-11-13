from unittest.mock import Mock

import pytest

from agent.schemas import (
    EvidenceReview,
    PreparedQuery,
    SearchQuery,
    ToolSelection,
    UnderstoodRequest,
)


@pytest.fixture
def semantic_model():
    """Deterministic model responses for execution tests, not semantic quality evaluation."""

    def configure(agent, tool):
        if not hasattr(agent.llm, "structured"):
            agent.llm.structured = Mock()
        model = agent.llm.structured

        def respond(prompt, payload, schema, deadline):
            if schema is UnderstoodRequest:
                return UnderstoodRequest(
                    question=payload["question"], required_facts=["Requested facts"]
                )
            if schema is ToolSelection:
                if isinstance(model.return_value, PreparedQuery):
                    prepared = model.return_value
                    names = {
                        "documents": "search_documents",
                        "conversation": "read_conversation",
                        "team": "get_my_team",
                        "jira": "read_jira",
                    }
                    return ToolSelection(tool=names[prepared.intent], jira=prepared.jira)
                selected = tool() if callable(tool) else tool
                return ToolSelection(tool=selected)
            if schema is EvidenceReview:
                return EvidenceReview(
                    verdict="sufficient" if payload["records"] else "insufficient",
                    reason="Test evidence assessment",
                )
            if schema is SearchQuery:
                return SearchQuery(query=payload["question"])
            return model.return_value

        model.side_effect = respond
        return model

    return configure

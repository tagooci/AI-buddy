import json
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from agent.schemas import AgentError, Deadline, GitHubRequest
from agent.tools import github

BASE = "/repos/fixture/demo"


def pr(number, *, state="open", merged=False, author="intern", draft=False):
    return {
        "number": number,
        "title": f"Change {number}",
        "state": state,
        "merged": merged,
        "user": {"login": author},
        "draft": draft,
        "head": {"sha": f"{number:040x}"},
    }


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("GITHUB_DEMO_REPOSITORY", "fixture/demo")
    monkeypatch.setenv("GITHUB_DEMO_AUTHOR", "intern")
    monkeypatch.setenv("GITHUB_DEMO_TOKEN", "synthetic-token")
    payloads = {}
    calls = []

    def open_url(request, *, timeout):
        url = urlsplit(request.full_url)
        assert url.hostname == "api.github.com"
        assert request.get_header("Authorization") == "Bearer synthetic-token"
        params = parse_qs(url.query)
        calls.append((url.path, params))
        entry = payloads[url.path]
        result = entry(params) if callable(entry) else entry
        if isinstance(result, Exception):
            raise result
        return BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(github, "urlopen", open_url)
    user = uuid4()

    def run(**kwargs):
        return github.read_github_for_demo_user(
            user, user, GitHubRequest(**kwargs), Deadline.after(5)
        )

    return run, payloads, calls


def test_list_filters_author_and_reads_details_for_closed_prs(provider):
    run, data, calls = provider
    data.update(
        {
            f"{BASE}/pulls": [
                pr(7, author="someone"),
                pr(6, state="closed"),
                pr(5, draft=True),
                pr(4),
            ],
            f"{BASE}/pulls/6": pr(6, state="closed", merged=True),
        }
    )
    answer = run(action="list")
    assert {source.url.rsplit("/", 1)[-1] for source in answer.sources} == {"4", "5", "6"}
    assert "влит" in answer.content and "черновик" in answer.content
    assert calls[0][1]["state"] == ["all"]
    data[f"{BASE}/pulls"] = [pr(7, author="someone")]
    assert run().status == "insufficient_context"
    assert run(action="list").sources == []
    assert run(repository="fixture/unlinked").status == "needs_clarification"


def test_latest_closed_pr_cites_current_closer_and_published_review(provider):
    run, data, _ = provider
    closed = pr(6, state="closed") | {"closed_at": "2030-05-01T12:00:00Z"}
    data.update(
        {
            f"{BASE}/pulls": [pr(7, author="someone"), closed],
            f"{BASE}/pulls/6": closed,
            f"{BASE}/issues/6/events": [
                {
                    "event": "closed",
                    "created_at": "2030-05-01T11:00:00Z",
                    "actor": {"login": "old"},
                },
                {
                    "event": "closed",
                    "created_at": closed["closed_at"],
                    "actor": {"login": "reviewer"},
                },
            ],
            f"{BASE}/pulls/6/reviews": [
                {"id": 1, "state": "APPROVED", "user": {"login": "former"}, "body": ""},
                {"id": 2, "state": "DISMISSED", "user": {"login": "former"}, "body": ""},
                {
                    "id": 3,
                    "state": "CHANGES_REQUESTED",
                    "user": {"login": "reviewer"},
                    "body": "Check the fixture.",
                },
            ],
            f"{BASE}/pulls/6/comments": [
                {"id": 4, "user": {"login": "reviewer"}, "body": "Inline note."}
            ],
            f"{BASE}/issues/6/comments": [
                {"id": 5, "user": {"login": "intern"}, "body": "Discussion note."}
            ],
        }
    )
    answer = run()
    assert "закрыт без слияния" in answer.content
    assert "reviewer" in answer.content and "former" not in answer.content
    assert answer.content.count("15:00:00") == 1
    assert {s.url.split("#")[-1] for s in answer.sources if "#" in s.url} == {
        "pullrequestreview-3",
        "discussion_r4",
        "issuecomment-5",
    }


def test_attention_reports_verified_failures_and_incomplete_prs(provider):
    run, data, _ = provider
    data.update(
        {
            f"{BASE}/pulls": [pr(7), pr(6), pr(5, author="someone")],
            f"{BASE}/pulls/7/reviews": [
                {"state": "CHANGES_REQUESTED", "user": {"login": "reviewer"}}
            ],
            f"{BASE}/pulls/6/reviews": [],
            f"{BASE}/commits/{7:040x}/check-runs": {
                "check_runs": [
                    {"name": "Fixture build", "status": "completed", "conclusion": "failure"}
                ],
                "total_count": 1,
            },
            f"{BASE}/commits/{6:040x}/check-runs": URLError("synthetic offline"),
        }
    )
    answer = run(action="attention")
    assert "Fixture build" in answer.content and "запрошены правки" in answer.content
    assert "Не удалось полностью проверить" in answer.content
    assert [s.url.rsplit("/", 1)[-1] for s in answer.sources] == ["7"]
    data[f"{BASE}/pulls"] = [pr(6)]
    assert run(action="attention").status == "insufficient_context"


@pytest.mark.parametrize(
    ("status", "headers", "code", "retryable"),
    [
        (404, {}, "GITHUB_NOT_FOUND", False),
        (403, {"X-RateLimit-Remaining": "0"}, "GITHUB_RATE_LIMIT", False),
        (503, {}, "GITHUB_UNAVAILABLE", True),
    ],
)
def test_github_http_failures_keep_public_error_codes(provider, status, headers, code, retryable):
    run, data, _ = provider
    data[f"{BASE}/pulls/7"] = HTTPError(
        "https://api.github.com", status, "synthetic", headers, None
    )
    with pytest.raises(AgentError) as failure:
        run(number=7)
    assert (failure.value.code, failure.value.retryable) == (code, retryable)


def test_invalid_repository_payload_is_reported_as_provider_failure(provider):
    run, data, _ = provider
    data[f"{BASE}/pulls"] = {"unexpected": "fixture"}
    with pytest.raises(AgentError) as failure:
        run(action="list")
    assert failure.value.code == "GITHUB_UNAVAILABLE"

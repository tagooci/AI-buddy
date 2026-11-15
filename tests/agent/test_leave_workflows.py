from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent.clients.jira import JiraError
from agent.leave_queries import query_leave
from agent.schemas import Deadline, LeaveRequest
from agent.tools.jira_leave import JiraLeaveTools, LeaveConfig

START = "2030-05-02T09:00:00+02:00"
END = "2030-05-02T18:00:00+02:00"
FIELDS = dict(summary="Тестовый отпуск", kind_id="10", starts_at=START, ends_at=END)


class LeaveProvider:
    def __init__(self):
        self.config = SimpleNamespace(
            base_url="https://jira.example.test", email="fixture@example.test"
        )
        self.form = LeaveConfig(
            "1",
            "2",
            "test-manager",
            "customfield_1",
            "customfield_2",
            "customfield_3",
            "customfield_4",
        )
        self.rows = [self.row(1, "2030-05-01T12:00:00Z"), self.row(2, "2030-05-01T13:00:00Z")]
        self.posts = []
        self.post_error = None
        self.required_extra = False
        self.duplicate = False
        self.approval = "declined"

    def row(self, number, created):
        return {
            "serviceDeskId": "1",
            "requestTypeId": "2",
            "issueKey": f"DEMO-{number}",
            "summary": FIELDS["summary"],
            "currentStatus": {"status": "Тестовый статус"},
            "createdDate": {"iso8601": created},
            "requestFieldValues": [
                {"fieldId": key, "value": value}
                for key, value in {
                    self.form.kind_field: {"id": "10"},
                    self.form.start_field: START,
                    self.form.end_field: END,
                    self.form.manager_field: [{"accountId": "test-manager"}],
                }.items()
            ],
        }

    def myself(self):
        return {"timeZone": "Europe/Zurich"}

    def _request(self, path, *, params=None, payload=None):
        if path == "/rest/api/3/user":
            assert params == {"accountId": "test-manager"}
            return {"displayName": "Тестовый руководитель"}
        base = "/rest/servicedeskapi/request"
        if path.endswith("/field"):
            fields = [
                {
                    "fieldId": key,
                    "name": key,
                    "required": True,
                    "validValues": [{"value": "10", "label": "Тестовый отпуск"}]
                    if key == self.form.kind_field
                    else [],
                }
                for key in (
                    "summary",
                    self.form.kind_field,
                    self.form.start_field,
                    self.form.end_field,
                    self.form.manager_field,
                )
            ]
            if self.required_extra:
                fields.append({"fieldId": "new", "name": "Новое", "required": True})
            return {"requestTypeFields": fields}
        if path == base and payload is not None:
            self.posts.append(payload)
            if self.post_error:
                raise self.post_error
            return self.row(3, "2030-05-01T14:00:00Z")
        if path == base:
            assert params["requestOwnership"] == "OWNED_REQUESTS"
            assert params["requestStatus"] == "ALL_REQUESTS"
            start = params["start"]
            row = self.rows[0 if self.duplicate else start]
            return {"start": start, "values": [row], "isLastPage": start == len(self.rows) - 1}
        if path.endswith("/approval"):
            return {
                "start": 0,
                "isLastPage": True,
                "values": [
                    {
                        "id": "1",
                        "name": "Тестовое согласование",
                        "finalDecision": self.approval,
                        "createdDate": {"iso8601": "2030-05-01T13:00:00Z"},
                        "approvers": [
                            {
                                "approver": {"accountId": "test-manager"},
                                "approverDecision": self.approval,
                            }
                        ],
                    }
                ],
            }
        if path.endswith("/comment"):
            start = params["start"]
            comments = [
                ("old", True, "test-manager", "12"),
                ("private", False, "test-manager", "14"),
                ("other", True, "test-colleague", "14"),
                ("public", True, "test-manager", "14"),
            ][start : start + 2]
            return {
                "start": start,
                "isLastPage": start == 2,
                "values": [
                    {
                        "id": key,
                        "body": key,
                        "public": public,
                        "author": {"accountId": author, "displayName": "Тестовый автор"},
                        "created": {"iso8601": f"2030-05-01T{hour}:00:00Z"},
                    }
                    for key, public, author, hour in comments
                ],
            }
        return next(row for row in self.rows if path == f"{base}/{row['issueKey']}")


@pytest.fixture
def leave():
    provider = LeaveProvider()
    return provider, JiraLeaveTools(provider, provider.form)


def test_create_uses_current_form_and_trusted_manager(leave):
    provider, tools = leave
    result = tools.create_leave_request(**FIELDS)
    assert result.key == "DEMO-3"
    [post] = provider.posts
    assert post["serviceDeskId"] == "1"
    assert post["requestTypeId"] == "2"
    sent = post["requestFieldValues"]
    assert sent[provider.form.manager_field] == [{"accountId": "test-manager"}]
    assert sent[provider.form.start_field] == "2030-05-02T09:00:00.000+0200"


@pytest.mark.parametrize(
    ("updates", "extra", "code"),
    [
        ({"starts_at": "2030-05-02T09:00:00"}, False, "JIRA_INVALID_REQUEST"),
        ({"ends_at": START}, False, "JIRA_INVALID_REQUEST"),
        ({"kind_id": "unknown"}, False, "JIRA_INVALID_REQUEST"),
        ({}, True, "JIRA_CONFIGURATION_ERROR"),
    ],
)
def test_invalid_form_or_input_never_posts(leave, updates, extra, code):
    provider, tools = leave
    provider.required_extra = extra
    with pytest.raises(JiraError) as error:
        tools.create_leave_request(**(FIELDS | updates))
    assert error.value.code == code
    assert provider.posts == []


@pytest.mark.parametrize(
    ("provider_code", "status", "expected"),
    [
        ("JIRA_TIMEOUT", None, "JIRA_CREATE_OUTCOME_UNKNOWN"),
        ("JIRA_INVALID_REQUEST", 400, "JIRA_INVALID_REQUEST"),
        ("JIRA_INVALID_RESPONSE", None, "JIRA_CREATE_OUTCOME_UNKNOWN"),
    ],
)
def test_failed_post_is_never_repeated(leave, provider_code, status, expected):
    provider, tools = leave
    provider.post_error = JiraError(
        provider_code, "Synthetic", retryable=status is None, status_code=status
    )
    with pytest.raises(JiraError) as error:
        tools.create_leave_request(**FIELDS)
    assert error.value.code == expected
    assert len(provider.posts) == 1


def test_search_counts_owned_requests_and_filters_by_kind_dates_and_approval(leave):
    provider, tools = leave
    assert tools.count_my_leave_requests().total == 2
    assert tools.latest_my_leave_request().key == "DEMO-2"
    found = tools.search_my_leave_requests(
        status="declined",
        kind="Тестовый отпуск",
        date_from="2030-05-02",
        date_to="2030-05-02",
        text="DEMO-1",
    )
    assert [row.key for row in found] == ["DEMO-1"]
    assert tools.search_my_leave_requests(date_from="2030-05-03") == []
    assert tools.search_my_leave_requests(
        date_from="2030-05-01", date_to="2030-05-01", date_field="created"
    )
    assert tools.search_my_leave_requests(status="approved") == []
    for filters in (
        {"kind": "unknown"},
        {"date_from": "bad"},
        {"date_from": "2030-05-03", "date_to": "2030-05-01"},
    ):
        with pytest.raises(JiraError) as error:
            tools.search_my_leave_requests(**filters)
        assert error.value.code == "JIRA_INVALID_REQUEST"
    provider.duplicate = True
    with pytest.raises(JiraError) as error:
        tools.all_my_leave_requests()
    assert error.value.code == "JIRA_RESULTS_CHANGED"


def test_refusal_only_quotes_public_comments_from_rejecting_approver(leave):
    provider, tools = leave
    assert [item.id for item in tools.refusal_comments("DEMO-2")] == ["public"]
    user = SimpleNamespace()
    result = query_leave(
        user, tools, LeaveRequest(action="refusal", issue_key="DEMO-2"), Deadline.after(5)
    )
    assert "public" in result.content
    for excluded in ("private", "old", "other"):
        assert excluded not in result.content
    assert [source.url for source in result.sources] == ["https://jira.example.test/browse/DEMO-2"]
    provider.approval = "approved"
    with pytest.raises(JiraError):
        tools.refusal_comments("DEMO-2")


def test_leave_query_paginates_and_creates_a_separate_draft_for_revision(leave):
    provider, tools = leave
    agent = SimpleNamespace(
        user_id=uuid4(),
        operation_id=uuid4(),
        leave_store=Mock(),
    )
    agent.leave_store.draft.return_value = {"state": "draft", "id": "synthetic"}
    deadline = Deadline.after(5)
    page = query_leave(agent, tools, LeaveRequest(action="my_requests", limit=1), deadline)
    assert "DEMO-2" in page.content and "DEMO-1" not in page.content
    assert "следующая страница" in page.content
    count = query_leave(agent, tools, LeaveRequest(action="count"), deadline)
    assert "**2**" in count.content
    latest = query_leave(agent, tools, LeaveRequest(action="latest"), deadline)
    assert "DEMO-2" in latest.content
    revised = query_leave(
        agent, tools, LeaveRequest(action="revise_refused", issue_key="DEMO-2"), deadline
    )
    assert revised.leave_draft_id == "synthetic"
    assert agent.leave_store.draft.call_args.args[:3] == (agent.user_id, agent.operation_id, FIELDS)
    assert provider.posts == []
    with pytest.raises(JiraError) as error:
        query_leave(agent, tools, LeaveRequest(action="refusal", issue_key="DEMO-99"), deadline)
    assert error.value.code == "JIRA_FORBIDDEN"


def test_uncertain_submission_only_reports_matching_evidence(leave):
    provider, tools = leave
    store = Mock()
    agent = SimpleNamespace(user_id=uuid4(), leave_store=store)
    operation = {"sending_at": datetime(2030, 5, 1, 12, 30, tzinfo=UTC), "payload": FIELDS}
    store.uncertain.return_value = [operation]
    request = LeaveRequest(action="recover")
    result = query_leave(agent, tools, request, Deadline.after(5))
    assert "DEMO-2" in result.content and "DEMO-1" not in result.content
    assert len(result.sources) == 1
    store.uncertain.return_value = [operation | {"payload": FIELDS | {"summary": "Другая заявка"}}]
    assert not query_leave(agent, tools, request, Deadline.after(5)).sources
    assert provider.posts == []


@pytest.fixture
def leave_agent(leave, database_url, config, monkeypatch):
    from sqlalchemy import create_engine, delete

    from agent import leave_flow
    from agent.leave_store import LeaveStore, leave_inputs, leave_operations

    engine = create_engine(database_url)
    provider, tools = leave
    store = LeaveStore(engine)
    user = uuid4()
    monkeypatch.setattr(leave_flow, "leave_tools", lambda agent, deadline: tools)

    def run(action, *, operation=None, **kwargs):
        context = SimpleNamespace(
            user_id=user,
            operation_id=operation or uuid4(),
            leave_store=store,
            config=config,
        )
        return leave_flow.run_leave(
            context, LeaveRequest(action=action, **kwargs), Deadline.after(5)
        )

    try:
        yield provider, store, user, run
    finally:
        with engine.begin() as connection:
            connection.execute(delete(leave_inputs).where(leave_inputs.c.user_id == str(user)))
            connection.execute(
                delete(leave_operations).where(leave_operations.c.user_id == str(user))
            )
        engine.dispose()


def test_draft_collects_multiple_turns_resumes_and_deletes_without_posting(leave_agent):
    provider, store, user, run = leave_agent
    operation = uuid4()
    initial = run("draft", summary=FIELDS["summary"], operation=operation)
    assert initial.status == "needs_clarification"
    assert "Тестовый отпуск" in initial.content
    draft_id = initial.leave_draft_id
    assert store.collecting(user)["id"] == draft_id
    replay = run("draft", summary="Не применять повторно", operation=operation)
    assert replay.leave_draft_id == draft_id
    assert store.load(user, draft_id)["payload"]["summary"] == FIELDS["summary"]
    invalid = run("draft", kind="unknown", starts_at=START, ends_at=END)
    assert invalid.status == "needs_clarification"
    final = run("draft", kind="Тестовый отпуск")
    assert final.leave_draft_id == draft_id
    assert "Тестовый руководитель" in final.content
    assert store.load(user, draft_id)["payload"] == FIELDS
    assert run("drafts").show_leave_drafts
    assert run("resume_draft").leave_draft_id == draft_id
    delete_operation = uuid4()
    assert "1" in run("delete_drafts", operation=delete_operation).content
    assert store.load(user, draft_id)["state"] == "deleted"
    assert run("resume_draft").leave_draft_id is None
    assert run("confirm", confirmation_id=draft_id).sources == []
    assert provider.posts == []


def test_rejected_post_can_be_reconfirmed_but_timeout_leaves_uncertain_marker(leave_agent):
    provider, store, user, run = leave_agent
    draft = run(
        "draft", summary="Новая заявка после смены", kind="10", starts_at=START, ends_at=END
    )
    draft_id = draft.leave_draft_id
    provider.post_error = JiraError("JIRA_INVALID_REQUEST", "Синтетический отказ", status_code=400)
    result = run("confirm", confirmation_id=draft_id)
    assert result.status == "needs_clarification"
    assert store.load(user, draft_id)["state"] == "draft"
    provider.post_error = JiraError("JIRA_TIMEOUT", "Синтетический таймаут", retryable=True)
    result = run("confirm", confirmation_id=draft_id)
    assert result.sources == []
    assert [row["id"] for row in store.uncertain(user)] == [draft_id]
    run("confirm", confirmation_id=draft_id)
    assert len(provider.posts) == 2


@pytest.mark.parametrize(
    ("action", "expected_key"),
    [
        ("request", "key"),
        ("approvals", "items"),
        ("comments", "items"),
    ],
)
def test_agent_leave_reads_validate_form_and_return_structured_evidence(
    leave_agent, action, expected_key
):
    provider, _, _, run = leave_agent
    assert run(action).status == "needs_clarification"
    [record] = run(action, issue_key="DEMO-2")
    assert expected_key in record["data"]
    assert provider.posts == []

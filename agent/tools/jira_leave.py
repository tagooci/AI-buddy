"""Standalone JSM leave requests. No agent registration or approval mutation.

The credential owner is the reporter. The manager comes only from trusted config.
Creation is not idempotent: never automatically retry an uncertain POST outcome.
"""

import os
import re
from dataclasses import dataclass
from datetime import datetime

from agent.clients.jira import JiraClient, JiraConfig, JiraError
from agent.tools.jira import JiraTools, _integer, _key, _string
from contracts.jira import JiraModel, JiraPage


@dataclass(frozen=True)
class LeaveConfig:
    service_desk_id: str
    request_type_id: str
    manager_account_id: str
    kind_field: str
    start_field: str
    end_field: str
    manager_field: str

    def __post_init__(self):
        if not all(
            re.fullmatch(r"[1-9][0-9]*", v) for v in (self.service_desk_id, self.request_type_id)
        ):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Задайте ID портала и типа заявки.")
        if not self.manager_account_id or any(ord(c) < 33 for c in self.manager_account_id):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Задайте JIRA_LEAVE_MANAGER_ACCOUNT_ID.")
        fields = (self.kind_field, self.start_field, self.end_field, self.manager_field)
        if len(set(fields)) != 4 or not all(re.fullmatch(r"customfield_[0-9]+", v) for v in fields):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Некорректные поля заявки на отсутствие.")

    @classmethod
    def from_env(cls):
        return cls(
            *(
                os.getenv("JIRA_LEAVE_" + key, "").strip()
                for key in (
                    "SERVICE_DESK_ID",
                    "REQUEST_TYPE_ID",
                    "MANAGER_ACCOUNT_ID",
                    "KIND_FIELD",
                    "START_FIELD",
                    "END_FIELD",
                    "MANAGER_FIELD",
                )
            )
        )


class LeaveOption(JiraModel):
    id: str
    label: str


class LeaveField(JiraModel):
    id: str
    name: str
    required: bool
    options: list[LeaveOption]


class LeaveRequest(JiraModel):
    key: str
    summary: str
    status: str
    url: str
    # Original JSON values preserve dates, selected options and manager identities.
    fields: dict


class LeaveRequestCount(JiraModel):
    total: int
    includes_closed: bool = True
    includes_drafts: bool = False


class LeaveApproval(JiraModel):
    id: str
    name: str
    decision: str
    approvers: dict[str, str]


class LeaveComment(JiraModel):
    id: str
    text: str
    public: bool
    author: str | None
    created_at: str


class JiraLeaveTools:
    def __init__(self, client: JiraClient, config: LeaveConfig):
        self.client = client
        self.config = config

    @classmethod
    def from_env(cls):
        return cls(JiraClient(JiraConfig.from_env()), LeaveConfig.from_env())

    def get_leave_fields(self) -> list[LeaveField]:
        c = self.config
        raw = self.client._request(
            f"/rest/servicedeskapi/servicedesk/{c.service_desk_id}"
            f"/requesttype/{c.request_type_id}/field"
        )
        return JiraTools._parse(
            lambda: [
                LeaveField(
                    id=f["fieldId"],
                    name=f["name"],
                    required=f["required"],
                    options=[
                        LeaveOption(id=v["value"], label=v["label"])
                        for v in f.get("validValues", [])
                    ],
                )
                for f in raw["requestTypeFields"]
            ]
        )

    def _request_model(self, raw):
        c = self.config
        if (
            str(raw.get("serviceDeskId")) != c.service_desk_id
            or str(raw.get("requestTypeId")) != c.request_type_id
        ):
            raise JiraError("JIRA_INVALID_REQUEST", "Это не заявка настроенного типа отсутствия.")
        return JiraTools._parse(
            lambda: LeaveRequest(
                key=raw["issueKey"],
                summary=raw["summary"],
                status=raw["currentStatus"]["status"],
                url=self.client.config.base_url.rstrip("/") + "/browse/" + raw["issueKey"],
                fields={f["fieldId"]: f.get("value") for f in raw["requestFieldValues"]},
            )
        )

    def get_leave_request(self, issue_key: str) -> LeaveRequest:
        _key(issue_key)
        return self._request_model(
            self.client._request(f"/rest/servicedeskapi/request/{issue_key}")
        )

    def validate_leave_request(
        self, *, summary: str, kind_id: str, starts_at: str, ends_at: str
    ) -> dict:
        """Validate against the current form without submitting a request.

        Dates require ISO8601 with explicit timezone; kind_id comes from the form.
        """
        _string(summary, "summary", 255)
        _string(kind_id, "kind_id", 100)
        dates = []
        for value in (starts_at, ends_at):
            try:
                dt = datetime.fromisoformat(value)
                if dt.utcoffset() is None:
                    raise ValueError
                dates.append(dt)
            except (TypeError, ValueError):
                raise JiraError(
                    "JIRA_INVALID_REQUEST", "Уточните дату, время и часовой пояс отсутствия."
                ) from None
        if dates[1] <= dates[0]:
            raise JiraError("JIRA_INVALID_REQUEST", "Окончание должно быть позже начала.")
        c = self.config
        fields = {f.id: f for f in self.get_leave_fields()}
        needed = {"summary", c.kind_field, c.start_field, c.end_field, c.manager_field}
        if not needed <= fields.keys() or any(
            f.required and f.id not in needed for f in fields.values()
        ):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Форма Jira изменилась; проверьте поля.")
        if kind_id not in {v.id for v in fields[c.kind_field].options}:
            raise JiraError("JIRA_INVALID_REQUEST", "Выберите допустимый вид отсутствия из формы.")
        return {
            "summary": summary.strip(),
            c.kind_field: {"id": kind_id},
            c.start_field: dates[0].strftime("%Y-%m-%dT%H:%M:%S.000%z"),
            c.end_field: dates[1].strftime("%Y-%m-%dT%H:%M:%S.000%z"),
            c.manager_field: [{"accountId": c.manager_account_id}],
        }

    def create_leave_request(
        self, *, summary: str, kind_id: str, starts_at: str, ends_at: str
    ) -> LeaveRequest:
        """Create once; validate first and never retry an uncertain POST."""
        values = self.validate_leave_request(
            summary=summary, kind_id=kind_id, starts_at=starts_at, ends_at=ends_at
        )
        c = self.config
        try:
            raw = self.client._request(
                "/rest/servicedeskapi/request",
                payload={
                    "serviceDeskId": c.service_desk_id,
                    "requestTypeId": c.request_type_id,
                    "requestFieldValues": values,
                },
            )
        except JiraError as error:
            if error.retryable or error.code == "JIRA_INVALID_RESPONSE":
                raise JiraError(
                    "JIRA_CREATE_OUTCOME_UNKNOWN",
                    "Результат создания неизвестен. Проверьте Jira перед повтором.",
                ) from None
            raise
        try:
            return self._request_model(raw)
        except JiraError:
            raise JiraError(
                "JIRA_CREATE_OUTCOME_UNKNOWN",
                "Jira приняла запрос, но ответ некорректен. Проверьте Jira перед повтором.",
            ) from None

    def _page(self, issue_key, suffix, parse, start, limit):
        _integer(start, "start", 0)
        _integer(limit, "limit", 1, 100)
        self.get_leave_request(issue_key)
        raw = self.client._request(
            f"/rest/servicedeskapi/request/{issue_key}/{suffix}",
            params={"start": start, "limit": limit},
        )

        def build():
            rows, last = raw["values"], raw["isLastPage"]
            if not isinstance(rows, list) or type(last) is not bool or raw["start"] != start:
                raise TypeError
            if not last and not rows:
                raise TypeError
            return JiraPage(
                items=[parse(r) for r in rows],
                has_more=not last,
                next_start_at=start + len(rows) if not last else None,
            )

        return JiraTools._parse(build)

    def get_my_leave_requests(self, *, start: int = 0, limit: int = 50) -> JiraPage[LeaveRequest]:
        """Requests created by the credential owner, in all statuses, for this form only."""
        _integer(start, "start", 0)
        _integer(limit, "limit", 1, 100)
        c = self.config
        raw = self.client._request(
            "/rest/servicedeskapi/request",
            params={
                "serviceDeskId": c.service_desk_id,
                "requestTypeId": c.request_type_id,
                "requestOwnership": "OWNED_REQUESTS",
                "requestStatus": "ALL_REQUESTS",
                "start": start,
                "limit": limit,
            },
        )

        def parse():
            rows, last = raw["values"], raw["isLastPage"]
            if (
                not isinstance(rows, list)
                or type(last) is not bool
                or type(raw["start"]) is not int
                or raw["start"] != start
                or (not last and not rows)
            ):
                raise TypeError
            return JiraPage[LeaveRequest](
                items=[self._request_model(r) for r in rows],
                has_more=not last,
                next_start_at=start + len(rows) if not last else None,
            )

        return JiraTools._parse(parse)

    def count_my_leave_requests(self) -> LeaveRequestCount:
        """Count every page; never present a partial page as the total."""
        seen = set()
        start = 0
        for _ in range(100):
            page = self.get_my_leave_requests(start=start, limit=100)
            for item in page.items:
                if item.key in seen:
                    raise JiraError(
                        "JIRA_RESULTS_CHANGED",
                        "Список заявок изменился во время подсчёта. Повторите запрос.",
                        retryable=True,
                    )
                seen.add(item.key)
            if not page.has_more:
                return LeaveRequestCount(total=len(seen))
            start = page.next_start_at
        raise JiraError("TOOL_RESULT_TOO_LARGE", "Заявок слишком много для полного подсчёта.")

    def get_leave_approvals(
        self, issue_key: str, *, start: int = 0, limit: int = 50
    ) -> JiraPage[LeaveApproval]:
        return self._page(
            issue_key,
            "approval",
            lambda r: LeaveApproval(
                id=r["id"],
                name=r["name"],
                decision=r["finalDecision"],
                approvers={
                    a["approver"]["accountId"]: a["approverDecision"] for a in r["approvers"]
                },
            ),
            start,
            limit,
        )

    def get_leave_comments(
        self, issue_key: str, *, start: int = 0, limit: int = 50
    ) -> JiraPage[LeaveComment]:
        return self._page(
            issue_key,
            "comment",
            lambda r: LeaveComment(
                id=r["id"],
                text=r["body"],
                public=r["public"],
                author=(r.get("author") or {}).get("displayName"),
                created_at=r["created"]["iso8601"],
            ),
            start,
            limit,
        )

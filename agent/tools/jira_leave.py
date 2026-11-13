"""Standalone JSM leave requests. No agent registration or approval mutation.

The credential owner is the reporter. The manager comes only from trusted config.
Creation is not idempotent: never automatically retry an uncertain POST outcome.
"""

import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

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
    created_at: str | None = None


class LeaveRequestCount(JiraModel):
    total: int
    includes_closed: bool = True
    includes_drafts: bool = False


class LeaveApproval(JiraModel):
    id: str
    name: str
    decision: str
    approvers: dict[str, str]
    created_at: str | None = None
    decided_at: str | None = None


class LeaveComment(JiraModel):
    id: str
    text: str
    public: bool
    author: str | None
    author_account_id: str | None = None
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
                created_at=raw.get("createdDate", {}).get("iso8601"),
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
            if error.status_code in {400, 401, 403, 404, 429}:
                raise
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

    def all_my_leave_requests(self):
        rows, seen, start = [], set(), 0
        for _ in range(100):
            page = self.get_my_leave_requests(start=start, limit=100)
            for item in page.items:
                if item.key in seen:
                    raise JiraError(
                        "JIRA_RESULTS_CHANGED",
                        "Список изменился. Повторите запрос.",
                        retryable=True,
                    )
                seen.add(item.key)
                rows.append(item)
            if not page.has_more:
                return rows
            start = page.next_start_at
        raise JiraError("TOOL_RESULT_TOO_LARGE", "Список слишком велик для полного поиска.")

    def count_my_leave_requests(self):
        return LeaveRequestCount(total=len(self.all_my_leave_requests()))

    @staticmethod
    def creation_key(item):
        if not item.created_at:
            raise JiraError("JIRA_INVALID_RESPONSE", "Jira не вернула дату создания заявки.")
        stamp = datetime.fromisoformat(item.created_at)
        if stamp.utcoffset() is None:
            raise JiraError("JIRA_INVALID_RESPONSE", "Дата создания без часового пояса.")
        return stamp.timestamp(), int(item.key.rsplit("-", 1)[-1])

    def search_my_leave_requests(
        self, *, status="all", kind="", text="", date_from="", date_to="", date_field="absence"
    ):
        rows = self.all_my_leave_requests()
        zone = None
        try:
            lower = date.fromisoformat(date_from) if date_from else None
            upper = date.fromisoformat(date_to) if date_to else None
            if lower and upper and upper < lower:
                raise ValueError
            if lower or upper:
                zone = ZoneInfo(self.client.myself()["timeZone"])
        except (ValueError, KeyError):
            raise JiraError("JIRA_INVALID_REQUEST", "Уточните период поиска.") from None
        if kind:
            options = next(
                f.options for f in self.get_leave_fields() if f.id == self.config.kind_field
            )
            option = next(
                (o for o in options if kind.casefold().strip() in {o.id, o.label.casefold()}), None
            )
            if option is None:
                raise JiraError(
                    "JIRA_INVALID_REQUEST", "Для поиска выберите точный вид отсутствия из формы."
                )
            rows = [
                r
                for r in rows
                if (r.fields.get(self.config.kind_field) or {}).get("id") == option.id
            ]
        result = []
        for row in rows:
            if text and text.casefold() not in (row.summary + " " + row.key).casefold():
                continue
            if lower or upper:
                a = (
                    row.created_at
                    if date_field == "created"
                    else row.fields.get(self.config.start_field)
                )
                b = a if date_field == "created" else row.fields.get(self.config.end_field)
                if not a or not b:
                    raise JiraError("JIRA_INVALID_RESPONSE", "У заявки отсутствуют даты.")
                try:
                    start_time, end_time = datetime.fromisoformat(a), datetime.fromisoformat(b)
                    if start_time.utcoffset() is None or end_time.utcoffset() is None:
                        raise ValueError
                except (ValueError, TypeError):
                    raise JiraError("JIRA_INVALID_RESPONSE", "Некорректные даты заявки.") from None
                lower_time = datetime.combine(lower, datetime.min.time(), zone) if lower else None
                upper_time = (
                    datetime.combine(upper + timedelta(days=1), datetime.min.time(), zone)
                    if upper
                    else None
                )
                if (
                    lower_time
                    and (
                        start_time < lower_time
                        if date_field == "created"
                        else end_time <= lower_time
                    )
                ) or (upper_time and start_time >= upper_time):
                    continue
            if status != "all" and self.approval_decision(row.key) != status:
                continue
            result.append(row)
        return sorted(result, key=self.creation_key, reverse=True)

    def latest_my_leave_request(self):
        rows = self.search_my_leave_requests()
        return rows[0] if rows else None

    def approval_history(self, key):
        rows, start = [], 0
        for _ in range(100):
            page = self.get_leave_approvals(key, start=start)
            rows.extend(page.items)
            if not page.has_more:
                return sorted(
                    rows,
                    key=lambda a: (
                        datetime.fromisoformat(a.created_at).timestamp()
                        if a.created_at
                        else int(a.id)
                    ),
                )
            start = page.next_start_at
        raise JiraError("TOOL_RESULT_TOO_LARGE", "Слишком много этапов согласования.")

    def approval_decision(self, key):
        rows = self.approval_history(key)
        return rows[-1].decision if rows else "none"

    def refusal_comments(self, key):
        approvals = self.approval_history(key)
        if not approvals or approvals[-1].decision != "declined":
            raise JiraError(
                "JIRA_INVALID_REQUEST", "У этой заявки нет актуального отказа согласующего."
            )
        approval = approvals[-1]
        authors = {a for a, decision in approval.approvers.items() if decision == "declined"}
        rows, start = [], 0
        for _ in range(100):
            page = self.get_leave_comments(key, start=start)
            for c in page.items:
                if (
                    c.public
                    and c.author_account_id in authors
                    and (
                        not approval.created_at
                        or datetime.fromisoformat(c.created_at)
                        >= datetime.fromisoformat(approval.created_at)
                    )
                ):
                    rows.append(c)
            if not page.has_more:
                return rows
            start = page.next_start_at
        raise JiraError("TOOL_RESULT_TOO_LARGE", "Слишком много комментариев.")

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
                created_at=r.get("createdDate", {}).get("iso8601"),
                decided_at=r.get("completedDate", {}).get("iso8601"),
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
                author_account_id=(r.get("author") or {}).get("accountId"),
                created_at=r["created"]["iso8601"],
            ),
            start,
            limit,
        )

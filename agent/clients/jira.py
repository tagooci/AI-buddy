"""Read-only Jira Cloud transport. Construction and imports perform no I/O."""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class JiraError(RuntimeError):
    """Safe public error; provider bodies and credentials are never exposed."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class JiraConfig:
    base_url: str
    email: str = field(repr=False)
    api_token: str = field(repr=False)
    # Scoped tokens use the Atlassian gateway; unscoped tokens can use the site URL.
    cloud_id: str | None = None
    board_id: int | None = None
    # Trusted server-side mapping. None means the owner of the API token.
    account_id: str | None = None
    request_timeout: float = 20

    def __post_init__(self) -> None:
        url = urlsplit(self.base_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in {"", "/"}
            or any(c.isspace() for c in self.base_url)
        ):
            raise JiraError(
                "JIRA_CONFIGURATION_ERROR", "JIRA_BASE_URL должен быть HTTPS-адресом сайта."
            )
        if not self.email.strip() or not self.api_token.strip():
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Задайте JIRA_EMAIL и JIRA_API_TOKEN.")
        if ":" in self.email or any(c in self.email + self.api_token for c in "\r\n\x00"):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Некорректные параметры авторизации Jira.")
        if self.cloud_id is not None and not re.fullmatch(r"[a-zA-Z0-9-]+", self.cloud_id):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Некорректный JIRA_CLOUD_ID.")
        if self.board_id is not None and (type(self.board_id) is not int or self.board_id < 1):
            raise JiraError(
                "JIRA_CONFIGURATION_ERROR", "JIRA_BOARD_ID должен быть положительным числом."
            )
        if self.account_id is not None and (
            not self.account_id.strip() or any(ord(c) < 32 for c in self.account_id)
        ):
            raise JiraError("JIRA_CONFIGURATION_ERROR", "Некорректный JIRA_ACCOUNT_ID.")
        if (
            isinstance(self.request_timeout, bool)
            or not isfinite(self.request_timeout)
            or not 0 < self.request_timeout <= 120
        ):
            raise JiraError(
                "JIRA_CONFIGURATION_ERROR", "Timeout Jira должен быть от 0 до 120 секунд."
            )

    @classmethod
    def from_env(cls) -> JiraConfig:
        """Read environment only. The caller explicitly loads .env if needed."""
        try:
            return cls(
                base_url=os.getenv("JIRA_BASE_URL", "").strip().rstrip("/"),
                email=os.getenv("JIRA_EMAIL", "").strip(),
                api_token=os.getenv("JIRA_API_TOKEN", "").strip(),
                cloud_id=os.getenv("JIRA_CLOUD_ID", "").strip() or None,
                board_id=int(os.environ["JIRA_BOARD_ID"]) if os.getenv("JIRA_BOARD_ID") else None,
                account_id=os.getenv("JIRA_ACCOUNT_ID", "").strip() or None,
                request_timeout=float(os.getenv("JIRA_REQUEST_TIMEOUT") or "20"),
            )
        except ValueError:
            raise JiraError(
                "JIRA_CONFIGURATION_ERROR", "Некорректные числовые настройки Jira."
            ) from None

    @property
    def api_base_url(self) -> str:
        if self.cloud_id:
            return f"https://api.atlassian.com/ex/jira/{self.cloud_id}"
        return self.base_url.rstrip("/")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward Authorization to a login page or a different host.
        return None


class JiraClient:
    """Only known read endpoints are exposed, including POST-based JQL search.

    Permissions are those of the configured Jira account. Application-level
    authorization for multiple AI Buddy users belongs to the future caller.
    """

    def __init__(
        self,
        config: JiraConfig,
        *,
        opener: Any = None,
        timeout_provider: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self._timeout_provider = timeout_provider
        self._opener = opener if opener is not None else build_opener(_NoRedirect())

    def _request(
        self,
        path: str,
        *,
        params: dict | None = None,
        payload: dict | None = None,
    ) -> dict[str, Any]:
        url = self.config.api_base_url + path
        if params:
            url += "?" + urlencode({k: v for k, v in params.items() if v is not None})
        credentials = base64.b64encode(
            f"{self.config.email}:{self.config.api_token}".encode()
        ).decode("ascii")
        request = Request(
            url,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={
                "Authorization": f"Basic {credentials}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST" if payload is not None else "GET",
        )
        try:
            timeout = self.config.request_timeout
            if self._timeout_provider is not None:
                timeout = min(timeout, self._timeout_provider())
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise JiraError("JIRA_INVALID_RESPONSE", "Ответ Jira слишком большой.")
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("errorMessages") or result.get("errors"):
                raise JiraError("JIRA_INVALID_RESPONSE", "Jira вернула неожиданный формат ответа.")
            return result
        except HTTPError as error:
            status = error.code
            retry_after = error.headers.get("Retry-After", "") if error.headers else ""
            error.close()
            code, message = {
                400: ("JIRA_INVALID_REQUEST", "Jira отклонила параметры запроса или JQL."),
                401: ("JIRA_UNAUTHORIZED", "Проверьте email и API token Jira."),
                403: ("JIRA_FORBIDDEN", "Недостаточно прав для чтения данных Jira."),
                404: ("JIRA_NOT_FOUND", "Объект Jira не найден или недоступен этому аккаунту."),
                429: ("JIRA_RATE_LIMITED", "Превышен лимит запросов к Jira."),
            }.get(status, ("JIRA_UNAVAILABLE", "Не удалось получить данные из Jira."))
            raise JiraError(
                code,
                message,
                status_code=status,
                retryable=status in {408, 429} or 500 <= status < 600,
                retry_after_seconds=int(retry_after) if retry_after.isdecimal() else None,
            ) from None
        except TimeoutError:
            raise JiraError("JIRA_TIMEOUT", "Jira не ответила вовремя.", retryable=True) from None
        except (URLError, OSError):
            raise JiraError("JIRA_UNAVAILABLE", "Нет соединения с Jira.", retryable=True) from None
        except (ValueError, UnicodeError):
            raise JiraError("JIRA_INVALID_RESPONSE", "Jira вернула некорректный JSON.") from None

    def myself(self) -> dict:
        return self._request("/rest/api/3/myself")

    def boards(self, *, start_at: int, limit: int, name: str | None = None) -> dict:
        return self._request(
            "/rest/agile/1.0/board",
            params={"startAt": start_at, "maxResults": limit, "name": name},
        )

    def board(self, board_id: int) -> dict:
        return self._request(f"/rest/agile/1.0/board/{board_id}")

    def issues(
        self,
        *,
        jql: str,
        fields: str,
        limit: int,
        next_page_token: str | None,
        board_id: int | None = None,
    ) -> dict:
        if board_id is not None:
            return self._request(
                f"/rest/software/1.0/board/{board_id}/issue",
                params={
                    "jql": jql,
                    "fields": fields,
                    "maxResults": limit,
                    "nextPageToken": next_page_token,
                },
            )
        return self._request(
            "/rest/api/3/search/jql",
            payload={
                "jql": jql,
                "fields": fields.split(","),
                "maxResults": limit,
                **({"nextPageToken": next_page_token} if next_page_token else {}),
            },
        )

    def issue(self, issue_key: str, fields: str) -> dict:
        return self._request(
            f"/rest/api/3/issue/{quote(issue_key, safe='')}", params={"fields": fields}
        )

    def comments(self, issue_key: str, *, start_at: int, limit: int) -> dict:
        return self._request(
            f"/rest/api/3/issue/{quote(issue_key, safe='')}/comment",
            params={
                "startAt": start_at,
                "maxResults": limit,
                "orderBy": "created",
            },
        )

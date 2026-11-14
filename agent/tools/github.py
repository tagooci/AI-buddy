"""Read pull requests and published feedback from a configured public repository."""

import hashlib
import json
import os
import re
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from agent.schemas import AgentAnswer, AgentError, AgentSource

REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
PAGE_SIZE = 50
MAX_PAGES = 5
DISPLAY_TIMEZONE = ZoneInfo("Europe/Moscow")


def _read(path, deadline, **params):
    url = f"https://api.github.com{path}"
    if params:
        url += "?" + urlencode(params)
    request = Request(url, headers={"Accept": "application/vnd.github+json"})
    if token := os.getenv("GITHUB_DEMO_TOKEN", "").strip():
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=deadline.remaining(10)) as response:
            raw = response.read(4_000_001)
        deadline.remaining()
        if len(raw) > 4_000_000:
            raise AgentError("GITHUB_RESPONSE_TOO_LARGE", "Ответ GitHub слишком большой.")
        return json.loads(raw)
    except HTTPError as error:
        if error.code == 404:
            raise AgentError("GITHUB_NOT_FOUND", "GitHub не нашёл репозиторий или PR.") from error
        if error.code == 429 or (
            error.code == 403
            and (
                error.headers.get("X-RateLimit-Remaining") == "0"
                or error.headers.get("Retry-After")
            )
        ):
            raise AgentError("GITHUB_RATE_LIMIT", "Исчерпан лимит запросов к GitHub.") from error
        raise _unavailable(retryable=error.code >= 500) from error
    except (URLError, OSError) as error:
        raise _unavailable(retryable=True) from error
    except (ValueError, UnicodeError) as error:
        raise _unavailable() from error


def _unavailable(*, retryable=False):
    return AgentError(
        "GITHUB_UNAVAILABLE", "Не удалось прочитать данные GitHub.", retryable=retryable
    )


def _pages(path, deadline, **params):
    for page in range(1, MAX_PAGES + 1):
        items = _read(path, deadline, per_page=PAGE_SIZE, page=page, **params)
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise _unavailable()
        yield from items
        if len(items) < PAGE_SIZE:
            return
    raise AgentError(
        "GITHUB_PAGE_LIMIT",
        "Достигнут предел просмотра страниц GitHub. Откройте PR по номеру или в GitHub.",
    )


def _my_pulls(path, author, deadline, *, state="all"):
    for item in _pages(path, deadline, state=state, sort="created", direction="desc"):
        if ((item.get("user") or {}).get("login") or "").casefold() == author.casefold():
            yield item


def _status(pr, reviews):
    if pr["merged"]:
        return "влит"
    if pr["state"] == "closed":
        return "закрыт без слияния"
    if pr["draft"]:
        return "черновик"
    decisions = {}
    for review in reviews:  # GitHub returns reviews in chronological order.
        if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            reviewer = review.get("user")
            if reviewer:
                decisions[reviewer["login"].casefold()] = review["state"]
    if "CHANGES_REQUESTED" in decisions.values():
        return "запрошены правки"
    if "APPROVED" in decisions.values():
        return "получено одобрение, PR открыт"
    return "открыт, решения по ревью нет"


def _plain(value, limit):
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[:limit] + "…"
    return re.sub(r"([\\`*_{}\[\]<>()#+.!|~>-])", r"\\\1", value)


def _source(repo, number, section, quote, anchor="", *, url=None):
    path = f"{repo}/pull/{number}"
    return AgentSource(
        title=f"PR #{number} · {section}",
        document_path=f"github/{path}{anchor}",
        section=section,
        url=url or f"https://github.com/{path}{anchor}",
        version=hashlib.sha256(quote.encode()).hexdigest(),
        quote=quote,
    )


CHECK_CONCLUSIONS = {
    "success": "прошла",
    "failure": "упала",
    "cancelled": "отменена",
    "skipped": "пропущена",
    "neutral": "нейтральный результат",
    "timed_out": "превышено время выполнения",
    "action_required": "требуется действие",
    "stale": "устарела",
    "startup_failure": "ошибка запуска",
}
CHECK_STATES = {
    "queued": "в очереди",
    "requested": "в очереди",
    "pending": "ожидает запуска",
    "waiting": "ожидает запуска",
    "in_progress": "выполняется",
}


def _check_runs(base, sha, deadline):
    path = f"{base}/commits/{sha}/check-runs"
    for page in range(1, MAX_PAGES + 1):
        payload = _read(path, deadline, filter="latest", per_page=PAGE_SIZE, page=page)
        checks = payload["check_runs"]
        if not isinstance(checks, list):
            raise ValueError("Invalid check runs")
        yield from checks
        if len(checks) < PAGE_SIZE or page * PAGE_SIZE >= payload["total_count"]:
            return
    raise AgentError("GITHUB_PAGE_LIMIT", "Слишком много проверок. Откройте вкладку Checks в PR.")


FAILED_CHECKS = {"failure", "timed_out", "action_required", "startup_failure"}
LOG_LIMIT = 512 * 1024
ERROR_LINE = re.compile(
    r"^(?:[\w./ -]+:\d+(?::\d+)?:\s+[A-Z]\d{3}\b|"
    r"\s*(?:E\s+)?[A-Za-z]*Error:\s+|FAIL: |FAILED\s+[^ (]|##\[error\])"
)
LOG_TOKEN = re.compile(r"(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]+")


def _head_sha(pr):
    sha = pr["head"]["sha"]
    if not re.fullmatch(r"[a-fA-F0-9]{40}", sha):
        raise ValueError("Invalid commit SHA")
    return sha


def _failed(check):
    return check["status"] == "completed" and check["conclusion"] in FAILED_CHECKS


def _job_errors(base, check, deadline):
    # Build the API path from the job ID of a GitHub Actions URL in this repository.
    path = urlsplit(check.get("html_url") or "")
    job = re.fullmatch(
        re.escape(base.removeprefix("/repos")) + r"/actions/runs/\d+/job/(\d+)", path.path, re.I
    )
    if path.scheme != "https" or path.netloc != "github.com" or not job:
        return []
    request = Request(f"https://api.github.com{base}/actions/jobs/{job[1]}/logs")
    if token := os.getenv("GITHUB_DEMO_TOKEN", "").strip():
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=deadline.remaining(8)) as response:
            raw = response.read(LOG_LIMIT + 1)
        deadline.remaining()
    except (URLError, OSError, AgentError):
        return []
    if len(raw) > LOG_LIMIT:
        return []
    excerpts = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = re.sub(r"^\d{4}-\d{2}-\d{2}T\S+\s+", "", line)
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if ERROR_LINE.match(line):
            line = LOG_TOKEN.sub("[скрыто]", line)
            if line not in excerpts:
                excerpts.append(line)
    return [_plain(line, 300) for line in excerpts[-5:]]


def _ci_answer(base, repo, number, pr, deadline, *, failure_details=False):
    sha = _head_sha(pr)
    heading = f"CI в PR #{number} · коммит {sha[:7]}"
    lines = [f"**{_plain(heading, 120)}**"]
    sources = [
        _source(
            repo, number, "Проверки", heading, url=f"https://github.com/{repo}/pull/{number}/checks"
        )
    ]
    seen = set()
    for check in _check_runs(base, sha, deadline):
        if check["id"] in seen:
            continue
        seen.add(check["id"])
        state = check["status"]
        status = (
            CHECK_CONCLUSIONS.get(check["conclusion"], "результат неизвестен")
            if state == "completed"
            else CHECK_STATES.get(state, "состояние неизвестно")
        )
        label = f"{check['name']} — {status}"
        lines.append(f"- {_plain(label, 250)}")
        if failure_details and _failed(check):
            errors = _job_errors(base, check, deadline)
            lines.extend(f"  - {line}" for line in errors)
            if not errors:
                lines.append(
                    "  - Детали ошибки доступны в журнале задания GitHub, если он сохранился."
                )
        url = check.get("html_url") or ""
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.netloc == "github.com":
            sources.append(_source(repo, number, _plain(check["name"], 150), label, url=url))
    if not seen:
        lines.append("Для этого коммита GitHub не вернул запусков проверок.")
    return AgentAnswer(
        content="\n".join(lines[:1] + [""] + lines[1:]),
        status="answered",
        sources=sources,
        basis="tools",
    )


def _closure_details(base, number, pr, deadline):
    closed_at = pr.get("closed_at")
    if not closed_at:
        return "GitHub не указал время и автора закрытия."

    date = datetime.fromisoformat(closed_at).astimezone(DISPLAY_TIMEZONE)
    login = None
    try:
        for event in _pages(f"{base}/issues/{number}/events", deadline):
            # Match the current closure when a PR has been closed and reopened before.
            if event.get("event") == "closed" and event.get("created_at") == closed_at:
                login = (event.get("actor") or {}).get("login")
                break
    except AgentError as error:
        if error.code not in {"GITHUB_NOT_FOUND", "GITHUB_PAGE_LIMIT", "GITHUB_UNAVAILABLE"}:
            raise

    details = f"Закрыт {date:%d.%m.%Y в %H:%M:%S} МСК"
    if login:
        return f"{details} · {_plain(login, 100)}."
    return f"{details}. Кто закрыл, по истории GitHub определить не удалось."


def _list_pulls(repo, pulls, deadline):
    lines = ["**Ваши PR в GitHub**"]
    sources = []
    for pr in pulls:
        if len(sources) == 20:
            lines.append("Показаны 20 последних PR.")
            break
        number = pr["number"]
        if type(number) is not int or number < 1:
            raise ValueError("Invalid PR number")
        if pr["state"] == "closed":
            detail = _read(f"/repos/{repo}/pulls/{number}", deadline)
            status = "влит" if detail["merged"] else "закрыт без слияния"
        else:
            status = "черновик" if pr["draft"] else "открыт"
        heading = f"PR #{number} «{pr['title'][:250]}» — {status}"
        lines.append(f"- {_plain(heading, 360)}")
        sources.append(_source(repo, number, "GitHub", heading))
    if not sources:
        lines = ["В этом репозитории не найдено PR от вашего GitHub-аккаунта."]
    return AgentAnswer(
        content="\n\n".join(lines), status="answered", sources=sources, basis="tools"
    )


def _attention(base, repo, author, deadline):
    lines = ["**Ваши открытые PR, требующие внимания**", ""]
    sources = []
    unavailable = []
    pulls = _my_pulls(f"{base}/pulls", author, deadline, state="open")
    truncated = False
    try:
        for index, pr in enumerate(pulls):
            if index == 20:
                truncated = True
                break
            number = pr["number"]
            if type(number) is not int or number < 1:
                raise ValueError("Invalid PR number")
            reasons = []
            incomplete = False
            try:
                reviews = _pages(f"{base}/pulls/{number}/reviews", deadline)
                if _status({**pr, "merged": False, "draft": False}, reviews) == "запрошены правки":
                    reasons.append("запрошены правки")
            except AgentError:
                incomplete = True
            try:
                failed = [
                    check["name"]
                    for check in _check_runs(base, _head_sha(pr), deadline)
                    if _failed(check)
                ]
                if failed:
                    reasons.append(f"ошибки CI: {', '.join(dict.fromkeys(failed))}")
            except AgentError:
                incomplete = True
            if incomplete:
                unavailable.append(f"#{number}")
            if reasons:
                label = f"PR #{number} «{pr['title'][:150]}» — {'; '.join(reasons)}"
                lines.append(f"- {_plain(label, 390)}")
                sources.append(_source(repo, number, "GitHub", label))
    except AgentError as error:
        if error.code != "GITHUB_PAGE_LIMIT":
            raise
        truncated = True

    if not sources:
        lines.append("Среди проверенных PR упавших проверок и запросов правок нет.")
    if unavailable:
        lines.extend(["", f"Не удалось полностью проверить: {', '.join(unavailable)}."])
    if truncated:
        lines.extend(["", "Проверена часть открытых PR."])
    return AgentAnswer(
        content="\n".join(lines),
        status="insufficient_context" if not sources and (unavailable or truncated) else "answered",
        sources=sources,
        basis="tools",
    )


def read_github_for_demo_user(user_id, demo_user_id, request, deadline):
    repo = os.getenv("GITHUB_DEMO_REPOSITORY", "").strip()
    author = os.getenv("GITHUB_DEMO_AUTHOR", "").strip()
    service = os.getenv("GITHUB_DEMO_SERVICE", "").strip()
    if (
        user_id != demo_user_id
        or not REPOSITORY.fullmatch(repo)
        or repo.split("/")[1] in {".", ".."}
        or not author
    ):
        raise AgentError("GITHUB_CONFIGURATION_ERROR", "GitHub не настроен для этого профиля.")
    if request.repository.strip().casefold() not in {"", repo.casefold(), service.casefold()}:
        return AgentAnswer(
            content=f"Для этого профиля подключён репозиторий {_plain(repo, 200)}. Его посмотреть?",
            status="needs_clarification",
            sources=[],
            basis="tools",
        )

    base = f"/repos/{repo}"
    try:
        number = request.number
        if number is None and request.action == "attention":
            return _attention(base, repo, author, deadline)
        if number is None:
            pulls = _my_pulls(f"{base}/pulls", author, deadline)
            if request.action == "list":
                return _list_pulls(repo, pulls, deadline)
            latest = next(pulls, None)
            number = latest["number"] if latest is not None else None
        if number is None:
            return AgentAnswer(
                content="В этом репозитории не найдено PR от вашего GitHub-аккаунта.",
                status="insufficient_context",
                sources=[],
                basis="tools",
            )
        if type(number) is not int or number < 1:
            raise ValueError("Invalid PR number")
        path = f"{base}/pulls/{number}"
        pr = _read(path, deadline)
        if request.checks or request.failure_details:
            return _ci_answer(
                base, repo, number, pr, deadline, failure_details=request.failure_details
            )
        reviews = list(_pages(f"{path}/reviews", deadline))
        inline = list(_pages(f"{path}/comments", deadline))
        discussion = list(_pages(f"{base}/issues/{number}/comments", deadline))
        status = _status(pr, reviews)
        heading = f"PR #{number} «{pr['title'][:250]}» — {status}"
        body = [f"**{_plain(heading, 360)}**"]
        if status == "закрыт без слияния":
            body.append(_closure_details(base, number, pr, deadline))
        sources = [_source(repo, number, "GitHub", "\n".join([heading, *body[1:]]))]
        groups = (
            ("Ревью", "pullrequestreview-", (r for r in reviews if r["state"] != "PENDING")),
            ("Комментарий к коду", "discussion_r", inline),
            ("Обсуждение PR", "issuecomment-", discussion),
        )
        for label, anchor, entries in groups:
            comments = [entry for entry in entries if (entry.get("body") or "").strip()]
            for entry in comments[-3:]:
                login = (entry.get("user") or {}).get("login") or "GitHub"
                quote = f"{login}: {entry['body'].strip()[:500]}"
                comment_id = entry["id"]
                if type(comment_id) is not int or comment_id < 1:
                    raise ValueError("Invalid comment ID")
                body.append(f"- {label} · {_plain(quote, 500)}")
                sources.append(_source(repo, number, label, quote, f"#{anchor}{comment_id}"))
            if len(comments) > 3:
                body.append(f"- {label} · показаны последние 3 из {len(comments)}.")
        if len(sources) == 1:
            body.append("Текстовых комментариев к PR нет.")
            if status == "закрыт без слияния":
                body.append("Причина закрытия в комментариях не указана.")
        return AgentAnswer(
            content="\n\n".join(body),
            status="answered",
            sources=sources,
            basis="tools",
        )
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        raise _unavailable() from error

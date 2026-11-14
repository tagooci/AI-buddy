"""Read pull requests and published feedback from a configured public repository."""

import hashlib
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from agent.schemas import AgentAnswer, AgentError, AgentSource

REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
PAGE_SIZE = 50
MAX_PAGES = 5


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


def _my_pulls(path, author, deadline):
    for item in _pages(path, deadline, state="all", sort="created", direction="desc"):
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


def _source(repo, number, section, quote, anchor=""):
    path = f"{repo}/pull/{number}"
    return AgentSource(
        title=f"PR #{number} · {section}",
        document_path=f"github/{path}{anchor}",
        section=section,
        url=f"https://github.com/{path}{anchor}",
        version=hashlib.sha256(quote.encode()).hexdigest(),
        quote=quote,
    )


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
        reviews = list(_pages(f"{path}/reviews", deadline))
        inline = list(_pages(f"{path}/comments", deadline))
        discussion = list(_pages(f"{base}/issues/{number}/comments", deadline))
        status = _status(pr, reviews)
        heading = f"PR #{number} «{pr['title'][:250]}» — {status}"
        body = [f"**{_plain(heading, 360)}**"]
        sources = [_source(repo, number, "GitHub", heading)]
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

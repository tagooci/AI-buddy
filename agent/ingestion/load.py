"""Read a fixed Playbook revision, from GitHub or a local Git checkout."""

from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from agent.schemas import AgentError, Deadline, SourceDocument

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CORPUS_BYTES = 32 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024
EXCLUDED = {".git", "node_modules", ".venv", "venv"}


def _document(path: str, content: bytes, repo: str, version: str) -> SourceDocument:
    text = content.decode("utf-8-sig").replace("\x00", "").strip()
    title = next(
        (line.lstrip("#").strip() for line in text.splitlines() if re.match(r"^#\s+\S", line)),
        PurePosixPath(path).stem,
    )
    return SourceDocument(
        path=path,
        title=title,
        content=text,
        version=version,
        url=f"https://github.com/{repo}/blob/{version}/{quote(path, safe='/')}",
    )


def _validate_repo(repo: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Expected GitHub owner/repository.")


def _get(url: str, deadline: Deadline, token: str = "") -> bytes:
    headers = {"User-Agent": "ai-buddy-playbook-indexer", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(url, headers=headers), timeout=deadline.remaining(30)) as response:
            data = response.read(MAX_DOWNLOAD_BYTES + 1)
        deadline.remaining()
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise ValueError("Playbook download is too large.")
        return data
    except (HTTPError, URLError, TimeoutError) as error:
        raise AgentError(
            "SEARCH_UNAVAILABLE", "Не удалось загрузить Playbook.", retryable=True
        ) from error


def load_github(
    repo: str = "avito-tech/playbook",
    revision: str = "master",
    *,
    deadline: Deadline | None = None,
    token: str = "",
) -> list[SourceDocument]:
    _validate_repo(repo)
    deadline = deadline or Deadline.after(120)
    try:
        commit = json.loads(
            _get(
                f"https://api.github.com/repos/{repo}/commits/{quote(revision, safe='')}",
                deadline,
                token,
            )
        )["sha"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Invalid commit SHA")
        archive = _get(f"https://codeload.github.com/{repo}/tar.gz/{commit}", deadline)
        documents: list[SourceDocument] = []
        total = 0
        # Read members in memory; never extract archive paths to the filesystem.
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                deadline.remaining()
                path = PurePosixPath(member.name)
                if not member.isfile() or len(path.parts) < 2:
                    continue
                relative = PurePosixPath(*path.parts[1:])
                if (
                    relative.suffix.lower() != ".md"
                    or ".." in relative.parts
                    or any(p in EXCLUDED for p in relative.parts)
                ):
                    continue
                total += member.size
                if member.size > MAX_FILE_BYTES or total > MAX_CORPUS_BYTES:
                    raise ValueError("Playbook content exceeds the indexing size limit.")
                file = tar.extractfile(member)
                if file is not None:
                    document = _document(str(relative), file.read(MAX_FILE_BYTES + 1), repo, commit)
                    if document.content:
                        documents.append(document)
        if not documents:
            raise ValueError("No Markdown documents in the Playbook revision.")
        return sorted(documents, key=lambda item: item.path)
    except (KeyError, ValueError, UnicodeError, tarfile.TarError) as error:
        raise AgentError(
            "SEARCH_UNAVAILABLE", "Некорректные данные репозитория Playbook."
        ) from error


def load_local(
    directory: str | Path,
    repo: str = "avito-tech/playbook",
    revision: str = "HEAD",
    *,
    deadline: Deadline | None = None,
) -> list[SourceDocument]:
    """Read tracked files at commit SHA, ignoring uncommitted local edits."""
    _validate_repo(repo)
    deadline = deadline or Deadline.after(120)
    directory = Path(directory).resolve(strict=True)

    def git(*args: str) -> bytes:
        result = subprocess.run(
            ["git", "-C", str(directory), *args],
            check=True,
            capture_output=True,
            timeout=deadline.remaining(30),
        )
        return result.stdout

    try:
        # --end-of-options prevents a user-provided revision becoming a Git flag.
        commit = (
            git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
            .decode()
            .strip()
        )
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise ValueError("Invalid commit")
        names = git("ls-tree", "-r", "-z", "--name-only", commit).decode().split("\x00")
        documents: list[SourceDocument] = []
        total = 0
        for name in names:
            path = PurePosixPath(name)
            if (
                not name
                or path.suffix.lower() != ".md"
                or ".." in path.parts
                or any(p in EXCLUDED for p in path.parts)
            ):
                continue
            object_name = f"{commit}:{name}"
            size = int(git("cat-file", "-s", object_name))
            total += size
            if size > MAX_FILE_BYTES or total > MAX_CORPUS_BYTES:
                raise ValueError("Playbook content exceeds the indexing size limit.")
            document = _document(name, git("show", object_name), repo, commit)
            if document.content:
                documents.append(document)
        if not documents:
            raise ValueError("No Markdown documents in the local Playbook revision.")
        return documents
    except (subprocess.SubprocessError, OSError, ValueError, UnicodeError) as error:
        raise AgentError(
            "SEARCH_UNAVAILABLE", "Не удалось прочитать локальную версию Playbook."
        ) from error

"""Local data adapters. No network requests, Git operations or default repository."""

from __future__ import annotations

import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, urlsplit

from agent.schemas import AgentError, Deadline, SourceDocument

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CORPUS_BYTES = 32 * 1024 * 1024


def read_text(path: Path) -> str:
    data = path.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds {MAX_FILE_BYTES} bytes: {path.name}")
    return data.decode("utf-8-sig").replace("\x00", "").strip()


# New formats can be implemented as adapters producing extracted text.
TEXT_READERS: dict[str, Callable[[Path], str]] = {".md": read_text, ".txt": read_text}


def load_local(
    directory: str | Path = DEFAULT_DATA_DIR,
    *,
    source_base_url: str | None = None,
    deadline: Deadline | None = None,
    readers: dict[str, Callable[[Path], str]] | None = None,
) -> list[SourceDocument]:
    """Relative paths identify files; versions are hashes of extracted content.

    A file URI records a local source without inventing a public HTTP link.
    The application must support local sources or supply a real source_base_url.
    """
    deadline = deadline or Deadline.after(120)
    adapters = TEXT_READERS if readers is None else readers
    root = Path(directory).resolve()
    if not root.is_dir():
        raise AgentError("INVALID_REQUEST", f"Папка данных не найдена: {root}")
    if source_base_url:
        parsed = urlsplit(source_base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise AgentError(
                "INVALID_REQUEST", "Нужен HTTP(S) URL источников без секретов и параметров."
            )
    documents: list[SourceDocument] = []
    total = 0
    try:
        for path in sorted(root.rglob("*")):
            deadline.remaining()
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            reader = adapters.get(path.suffix.lower())
            if reader is None:
                continue
            size = path.stat().st_size
            total += size
            if size > MAX_FILE_BYTES or total > MAX_CORPUS_BYTES:
                raise AgentError("INVALID_REQUEST", "Превышен допустимый размер файлов данных.")
            content = reader(path)
            if not content:
                continue
            title = next(
                (
                    line.lstrip("#").strip()
                    for line in content.splitlines()
                    if re.match(r"^#\s+\S", line)
                ),
                path.stem,
            )
            key = relative.as_posix()
            url = (
                source_base_url.rstrip("/") + "/" + quote(key, safe="/")
                if source_base_url
                else path.resolve().as_uri()
            )
            documents.append(
                SourceDocument(
                    path=key,
                    title=title,
                    url=url,
                    content=content,
                    version=sha256(content.encode("utf-8")).hexdigest(),
                )
            )
    except (OSError, UnicodeError, ValueError) as error:
        raise AgentError(
            "INVALID_REQUEST", "Не удалось прочитать текстовые файлы из папки данных."
        ) from error
    return documents

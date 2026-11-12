"""Markdown headings become parent context chunks; body fragments are searchable."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from agent.schemas import ParsedChunk, SourceDocument


@dataclass
class _Section:
    start: int
    body_start: int
    end: int
    level: int
    title: str
    parent: int | None
    heading_path: str


def document_id(document: SourceDocument):
    # Identity depends only on the relative data/ path, not machine, URL or contents.
    return uuid5(NAMESPACE_URL, "ai-buddy:data:" + document.path)


def _blocks(text: str) -> list[str]:
    """Keep fenced code blocks together while collecting paragraph/list blocks."""
    blocks: list[str] = []
    current: list[str] = []
    fence = ""
    for line in text.splitlines(keepends=True):
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
        if not line.strip() and not fence:
            if current:
                blocks.append("".join(current).strip())
                current = []
        else:
            current.append(line)
    if current:
        blocks.append("".join(current).strip())
    return blocks


def split_body(text: str, max_chars: int) -> list[str]:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive.")
    result: list[str] = []
    current = ""
    for block in _blocks(text):
        if len(block) > max_chars:
            if current:
                result.append(current)
                current = ""
            # Bound unusually large code/list blocks too; the parent retains the original.
            while block:
                end = min(len(block), max_chars)
                if end < len(block):
                    newline = block.rfind("\n", 0, end)
                    if newline > max_chars // 2:
                        end = newline + 1
                piece, block = block[:end].strip(), block[end:]
                if piece:
                    result.append(piece)
        elif current and len(current) + 2 + len(block) > max_chars:
            result.append(current)
            current = block
        else:
            current = current + "\n\n" + block if current else block
    if current:
        result.append(current)
    return result


def parse(document: SourceDocument, max_chars: int = 2400) -> list[ParsedChunk]:
    lines = document.content.splitlines(keepends=True)
    sections = [_Section(0, 0, len(lines), 0, document.title, None, document.title)]
    stack = [0]
    fence = ""
    for i, line in enumerate(lines):
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if not fence:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = ""
            continue
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if fence or heading is None:
            continue
        level, title = len(heading.group(1)), heading.group(2).strip()
        while len(stack) > 1 and sections[stack[-1]].level >= level:
            sections[stack.pop()].end = i
        parent = stack[-1]
        heading_path = sections[parent].heading_path
        if title != heading_path:
            heading_path += " → " + title
        sections.append(_Section(i, i + 1, len(lines), level, title, parent, heading_path))
        stack.append(len(sections) - 1)
    doc_id = document_id(document)
    parent_ids = [
        # Root and the first heading can share offset 0 and the same title.
        # Their heading levels distinguish the two different context nodes.
        uuid5(doc_id, f"{document.version}:section:{s.level}:{s.start}:{s.heading_path}")
        for s in sections
    ]
    chunks: list[ParsedChunk] = []
    for i, section in enumerate(sections):
        original = "".join(lines[section.start : section.end]).strip()
        if not original:
            continue
        chunks.append(
            ParsedChunk(
                id=parent_ids[i],
                document_id=doc_id,
                section=section.heading_path,
                content=original,
                parent_section_id=parent_ids[section.parent]
                if section.parent is not None
                else None,
                searchable=False,
            )
        )
        # Only the section's own body: child sections get their own searchable fragments.
        first_child = next((s.start for s in sections[i + 1 :] if s.parent == i), section.end)
        body = "".join(lines[section.body_start : first_child]).strip()
        for position, content in enumerate(split_body(body, max_chars)):
            chunks.append(
                ParsedChunk(
                    id=uuid5(parent_ids[i], f"fragment:{position}:{content}"),
                    document_id=doc_id,
                    section=section.heading_path,
                    content=content,
                    parent_section_id=parent_ids[i],
                    searchable=True,
                )
            )
    return chunks

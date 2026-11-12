"""Small-to-big context with exact source snapshots and a character budget."""

from dataclasses import replace

from psycopg.rows import dict_row

from agent.config import AgentConfig
from agent.schemas import AgentSource, ConnectionFactory, Deadline, SearchCandidate
from agent.search.lexical import FIELDS, candidate, search_connection


def build_context(
    selected: list[SearchCandidate],
    connect: ConnectionFactory,
    config: AgentConfig,
    deadline: Deadline,
) -> tuple[list[dict[str, str]], dict[str, AgentSource]]:
    parents: dict = {}
    ids = list({c.parent_section_id for c in selected if c.parent_section_id})
    if ids:
        with search_connection(connect, deadline) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"SELECT {FIELDS} FROM chunks c JOIN documents d ON d.id = c.document_id "
                    "WHERE c.id = ANY(%s) AND starts_with(d.url, %s)",
                    (ids, config.source_url_prefix),
                )
                parents = {row["id"]: candidate(row) for row in cur.fetchall()}
    records: list[dict[str, str]] = []
    sources: dict[str, AgentSource] = {}
    used: set[tuple] = set()
    remaining = config.context_max_chars
    for item in selected:
        parent = parents.get(item.parent_section_id)
        if (
            parent
            and parent.document_id == item.document_id
            and parent.version == item.version
            and item.content in parent.content
            and len(parent.content) <= config.parent_max_chars
        ):
            item = replace(parent, score=item.score, rerank_score=item.rerank_score)
        key = (item.document_id, item.section, item.content)
        if key in used:
            continue
        if any(
            r["document_path"] == item.document_path and item.content in r["content"]
            for r in records
        ):
            continue
        # Include only text actually shown to the model in the stored quote.
        overhead = (
            len(item.title) + len(item.section) + len(item.document_path) + len(item.url) + 120
        )
        available = remaining - overhead
        if available <= 0:
            continue
        content = item.content[:available]
        if not content.strip():
            continue
        source_id = f"S{len(records) + 1}"
        records.append(
            {
                "id": source_id,
                "title": item.title,
                "section": item.section,
                "document_path": item.document_path,
                "url": item.url,
                "content": content,
            }
        )
        sources[source_id] = AgentSource(
            title=item.title,
            document_path=item.document_path,
            section=item.section,
            url=item.url,
            version=item.version,
            quote=content,
        )
        used.add(key)
        remaining -= overhead + len(content)
    return records, sources

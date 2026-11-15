"""Recover bounded entity references from successful prior tool reads, never answer prose."""

from sqlalchemy import DateTime, bindparam, text


def load_entities(connect, user_id, before, *, reset_at=None):
    entities = []
    references = []
    github_pr_list = None
    with connect() as conn:
        rows = conn.execute(
            text("""
            SELECT c.checkpoint, r.id::text AS thread_id
            FROM message_requests r
            JOIN messages m ON m.id = r.user_message_id
            JOIN LATERAL (SELECT checkpoint FROM checkpoints
              WHERE thread_id = r.id::text ORDER BY checkpoint_id DESC LIMIT 1) c ON true
            WHERE r.user_id = :user_id AND m.created_at <
              (SELECT created_at FROM messages WHERE id = :before)
              AND (CAST(:reset_at AS timestamptz) IS NULL OR m.created_at > :reset_at)
            ORDER BY m.created_at DESC LIMIT 10
        """).bindparams(bindparam("reset_at", type_=DateTime(timezone=True))),
            {"user_id": user_id, "before": before, "reset_at": reset_at},
        ).mappings()
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

        serde = JsonPlusSerializer()
        for row in rows:
            channel = (
                "entity_records"
                if "entity_records" in row["checkpoint"].get("channel_versions", {})
                else "tool_records"
            )
            version = row["checkpoint"].get("channel_versions", {}).get(channel)
            if not version:
                continue
            blob = conn.execute(
                text("""SELECT type, blob FROM checkpoint_blobs
                WHERE thread_id=:thread AND channel=:channel AND version=:version
                AND checkpoint_ns='' """),
                {"thread": row["thread_id"], "version": version, "channel": channel},
            ).first()
            if not blob:
                continue
            for record in serde.loads_typed((blob.type, bytes(blob.blob))):
                data = record.get("data", {})
                if record.get("kind") == "github_pr_list" and github_pr_list is None:
                    github_pr_list = data.get("numbers", [])
                candidates = [data, *data.get("items", [])]
                for team in data.get("teams", []):
                    candidates.extend(team.get("members", []))
                for item in candidates:
                    if not isinstance(item, dict):
                        continue
                    reference = {
                        k: item[k]
                        for k in ("id", "key", "name", "summary", "project_key")
                        if k in item
                    }
                    if reference and reference not in references:
                        references.append(reference)
                for item in data.get("items", []):
                    if "id" in item and "name" in item and "type" in item:
                        entity = {k: item[k] for k in ("id", "name", "project_key") if k in item}
                        if entity not in entities:
                            entities.append(entity)
    result = {"boards": entities[:20], "entities": references[:50]}
    if github_pr_list is not None:
        result["github_pr_list"] = github_pr_list
    return result

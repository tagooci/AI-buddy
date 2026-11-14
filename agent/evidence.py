"""Preserve tool/document evidence between dependent steps with unique reference IDs."""


def snapshot_evidence(state):
    if state.get("tool_records"):
        return state["tool_records"]
    return [
        {"id": record["id"], "kind": "document", "data": record,
         **({"source": state["sources"][record["id"]]}
            if record["id"] in state.get("sources", {}) else {})}
        for record in state.get("records", [])
    ]


def dependency_evidence(state):
    evidence = state.get("task_evidence", [])
    records = []
    for index in state.get("task", {}).get("depends_on", []):
        if index >= len(evidence):
            continue
        for record in evidence[index]:
            records.append({**record, "id": f"step{index}_{record['id']}"})
    return records


def model_records(records):
    """Remove transport metadata, preserving facts and explicit completeness boundaries."""
    output = []
    for record in records:
        data = record.get("data", {})
        kind = record.get("kind")
        if kind == "onboarding" and data.get("configured"):
            data = {
                key: data[key] for key in
                ("configured", "started_on", "total", "completed", "limitations") if key in data
            } | {
                "completed_items": [
                    {"title": item["title"], "track": item["track"]}
                    for item in record["data"]["items"] if item["completed"]
                ],
                "pending_items": [
                    {"title": item["title"], "track": item["track"]}
                    for item in record["data"]["items"] if not item["completed"]
                ],
            }
        elif kind == "jira_task":
            data = {key: value for key, value in data.items()
                    if key not in {"id", "url", "created_at", "updated_at"}
                    and value is not None and value != []}
        elif kind == "team":
            data = {"teams": [{
                key: value for key, value in team.items()
                if key not in {"description", "channel_url"}
            } for team in data.get("teams", [])]}
        elif kind == "document":
            data = {key: value for key, value in data.items()
                    if key not in {"id", "url", "document_path"}}
        output.append({"id": record["id"], "kind": kind, "data": data})
    return output


def without_record_labels(content, record_ids):
    """Keep machine reference IDs in metadata, not in the user-facing prose."""
    import re

    labels = "|".join(re.escape(ref) for ref in record_ids)
    if not labels:
        return content
    group = rf"(?:{labels})(?:\s*[,;]\s*(?:{labels}))*"
    return re.sub(rf"\s*(?:\({group}\)|\[{group}\])", "", content).strip()

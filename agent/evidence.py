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

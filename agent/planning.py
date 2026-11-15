"""Resolve planned read arguments from structured evidence before requesting another model call."""

from agent.schemas import JiraRequest, ToolSelection


def planned_selection(task, attempted):
    if not task or not task.get("tool") or attempted:
        return None
    tool = task["tool"]
    if (tool == "read_jira" and task.get("jira") is None) or (
        tool == "read_github" and task.get("github") is None
    ):
        return None
    request = JiraRequest(**(task.get("jira") or {}))
    query = task.get("search_query", "").strip()
    records = task.get("runtime", {}).get("dependency_records", [])
    if task.get("depends_on") and tool == "search_documents":
        # These are trusted record fields, not keyword rules over the user's phrasing.
        subjects = []
        for record in records:
            data = record.get("data", {})
            if record.get("kind") == "jira_task":
                subjects.extend([data.get("summary", ""), (data.get("description") or "")[:800]])
            elif record.get("kind") == "document":
                subjects.append(data.get("title", ""))
        query = " ".join(dict.fromkeys(
            text for text in [query or task["question"], *subjects] if text
        ))[:2000]
    if task.get("depends_on") and tool == "read_jira":
        if request.action in {"task", "comments"} and not request.issue_key:
            keys = {
                r["data"]["key"] for r in records
                if r.get("kind") == "jira_task" and r.get("data", {}).get("key")
            }
            if len(keys) != 1:
                return None
            request = request.model_copy(update={"issue_key": keys.pop()})
    return ToolSelection(tool=tool, jira=request, github=task.get("github") or {}, search_query=query)

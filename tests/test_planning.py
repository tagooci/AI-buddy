from agent.planning import planned_selection


def test_search_uses_actual_task_subject_without_another_model_call():
    task = {
        "tool": "search_documents", "question": "Инструкции для этой задачи",
        "search_query": "разработка проверка", "depends_on": [0],
        "runtime": {"dependency_records": [{"kind": "jira_task", "data": {
            "key": "ABC-7", "summary": "Пагинация истории заказов",
            "description": "Стабильная сортировка, без дублей",
        }}]},
    }
    selection = planned_selection(task, [])
    assert "Пагинация истории заказов" in selection.search_query
    assert "Стабильная сортировка" in selection.search_query
    assert selection.tool == "search_documents"


def test_ambiguous_jira_reference_still_requires_resolution():
    task = {
        "tool": "read_jira", "question": "Комментарии к ней", "depends_on": [0],
        "jira": {"action": "comments"},
        "runtime": {"dependency_records": [
            {"kind": "jira_task", "data": {"key": "ABC-1"}},
            {"kind": "jira_task", "data": {"key": "ABC-2"}},
        ]},
    }
    assert planned_selection(task, []) is None
    task["runtime"]["dependency_records"].pop()
    assert planned_selection(task, []).jira.issue_key == "ABC-1"
    assert planned_selection(task, ["read_jira"]) is None


def test_planned_github_read_preserves_ci_and_repository_arguments():
    selection = planned_selection({
        "tool": "read_github", "question": "Проверки",
        "github": {"number": 7, "checks": True, "repository": "example/repo"},
    }, [])
    assert selection.github.number == 7
    assert selection.github.checks is True
    assert selection.github.repository == "example/repo"

import json
import sys
from unittest.mock import Mock

import pytest

from agent import jira_cli, jira_leave_cli
from agent.clients.jira import JiraError
from agent.tools.jira import JiraTools
from agent.tools.jira_leave import JiraLeaveTools, LeaveOption
from contracts.jira import JiraPage, JiraTask


def test_jira_cli_passes_filters_and_prints_machine_readable_results(monkeypatch, capsys):
    tools = Mock()
    tools.get_my_tasks.return_value = JiraPage[JiraTask](items=[], has_more=False)
    monkeypatch.setattr(jira_cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(JiraTools, "from_env", lambda: tools)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "jira_cli",
            "tasks",
            "--board-id",
            "5",
            "--include-done",
            "--limit",
            "2",
            "--next-page-token",
            "next",
        ],
    )
    jira_cli.main()
    tools.get_my_tasks.assert_called_once_with(
        board_id=5, include_done=True, limit=2, next_page_token="next"
    )
    assert json.loads(capsys.readouterr().out)["items"] == []


def test_leave_cli_lists_form_options_as_json(monkeypatch, capsys):
    tools = Mock()
    tools.get_leave_fields.return_value = [LeaveOption(id="1", label="Тестовый вид")]
    monkeypatch.setattr(jira_leave_cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(JiraLeaveTools, "from_env", lambda: tools)
    monkeypatch.setattr(sys, "argv", ["jira_leave_cli", "fields"])
    jira_leave_cli.main()
    assert json.loads(capsys.readouterr().out) == [{"id": "1", "label": "Тестовый вид"}]


@pytest.mark.parametrize(
    ("module", "tools_type", "command"),
    [
        (jira_cli, JiraTools, "myself"),
        (jira_leave_cli, JiraLeaveTools, "fields"),
    ],
)
def test_cli_provider_failures_have_nonzero_exit_and_json(
    monkeypatch, capsys, module, tools_type, command
):
    def unavailable():
        raise JiraError(
            "JIRA_RATE_LIMITED", "Synthetic rate limit", retryable=True, retry_after_seconds=3
        )

    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(tools_type, "from_env", unavailable)
    monkeypatch.setattr(sys, "argv", [module.__name__, command])
    with pytest.raises(SystemExit) as failure:
        module.main()
    assert failure.value.code == 1
    error = json.loads(capsys.readouterr().err)
    error = error.get("error", error)
    assert error["code"] == "JIRA_RATE_LIMITED" and error["retryable"] is True

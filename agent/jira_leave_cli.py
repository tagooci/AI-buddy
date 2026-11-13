"""Manual standalone leave tools: python -m agent.jira_leave_cli --help."""

import argparse
import json

from dotenv import load_dotenv
from pydantic import TypeAdapter

from agent.clients.jira import JiraError
from agent.tools.jira_leave import JiraLeaveTools


def main():
    parser = argparse.ArgumentParser(description="Jira leave requests (no approval writes)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fields")
    commands.add_parser("count")
    mine = commands.add_parser("my-requests")
    mine.add_argument("--start", type=int, default=0)
    mine.add_argument("--limit", type=int, default=50)
    for name in ("request", "approvals", "comments"):
        sub = commands.add_parser(name)
        sub.add_argument("issue_key")
        if name != "request":
            sub.add_argument("--start", type=int, default=0)
            sub.add_argument("--limit", type=int, default=50)
    create = commands.add_parser("create")
    for flag in ("summary", "kind-id", "starts-at", "ends-at"):
        create.add_argument("--" + flag, required=True)
    args = vars(parser.parse_args())
    command = args.pop("command")
    load_dotenv()
    try:
        tools = JiraLeaveTools.from_env()
        method = {
            "fields": tools.get_leave_fields,
            "count": tools.count_my_leave_requests,
            "my-requests": tools.get_my_leave_requests,
            "request": tools.get_leave_request,
            "approvals": tools.get_leave_approvals,
            "comments": tools.get_leave_comments,
            "create": tools.create_leave_request,
        }[command]
        result = method(**args)
    except JiraError as error:
        parser.exit(
            1,
            json.dumps(
                {"code": error.code, "message": error.message, "retryable": error.retryable},
                ensure_ascii=False,
            )
            + "\n",
        )
    print(TypeAdapter(type(result)).dump_json(result, indent=2).decode())


if __name__ == "__main__":
    main()

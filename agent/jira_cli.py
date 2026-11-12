"""Manual read-only smoke checks: python -m agent.jira_cli boards / tasks / task SCRUM-1."""

import argparse
import json

from dotenv import load_dotenv

from agent.clients.jira import JiraError
from agent.tools.jira import JiraTools


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Jira Cloud tools")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("myself")
    boards = commands.add_parser("boards")
    boards.add_argument("--name")
    board = commands.add_parser("board")
    board.add_argument("board_id", type=int)
    tasks = commands.add_parser("tasks")
    tasks.add_argument("--board-id", type=int)
    tasks.add_argument("--include-done", action="store_true")
    board_tasks = commands.add_parser("board-tasks")
    board_tasks.add_argument("board_id", type=int)
    search = commands.add_parser("search")
    search.add_argument("jql")
    search.add_argument("--board-id", type=int)
    task = commands.add_parser("task")
    task.add_argument("issue_key")
    comments = commands.add_parser("comments")
    comments.add_argument("issue_key")
    for command in (boards, tasks, board_tasks, search, comments):
        command.add_argument("--limit", type=int, default=50)
    for command in (boards, comments):
        command.add_argument("--start-at", type=int, default=0)
    for command in (tasks, board_tasks, search):
        command.add_argument("--next-page-token")
    args = vars(parser.parse_args())
    command = args.pop("command")
    # Local configuration is loaded explicitly, never at module import.
    load_dotenv()
    try:
        tools = JiraTools.from_env()
        method = {
            "myself": tools.get_myself,
            "boards": tools.list_boards,
            "board": tools.get_board,
            "tasks": tools.get_my_tasks,
            "board-tasks": tools.get_board_tasks,
            "search": tools.search_tasks,
            "task": tools.get_task,
            "comments": tools.get_comments,
        }[command]
        result = method(**args)
    except JiraError as error:
        parser.exit(
            1,
            json.dumps(
                {
                    "error": {
                        "code": error.code,
                        "message": error.message,
                        "retryable": error.retryable,
                        "retry_after_seconds": error.retry_after_seconds,
                    },
                },
                ensure_ascii=False,
            )
            + "\n",
        )
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()

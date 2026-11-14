"""Live, read-only scenario checks against configured sources; outputs stay local.

Run from the repository root:
PYTHONPATH=. .venv/bin/python scripts/evaluate_agent.py --issue-key PROJECT-123
The cases are execution probes, not a substitute for human relevance review.
"""

import argparse
import json
import logging
from pathlib import Path
from time import monotonic
from uuid import UUID

from dotenv import load_dotenv

from agent.clients.llm import LLMClient
from agent.config import AgentConfig
from agent.schemas import AgentError
from agent.service import Agent
from agent.tool_results import jira_for_demo_user
from app.config import get_config


class MeasuredModel(LLMClient):
    def __init__(self, config):
        super().__init__(config)
        self.calls = []

    def chat(self, *args, **kwargs):
        started = monotonic()
        try:
            return super().chat(*args, **kwargs)
        finally:
            schema = kwargs.get("response_schema")
            self.calls.append({
                "schema": schema.__name__ if schema else None,
                "seconds": round(monotonic() - started, 3),
            })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-key", required=True, help="A real task available to the demo user")
    parser.add_argument("--case", choices=["mentor", "first_task", "compound", "documents"])
    parser.add_argument("--output", type=Path, default=Path("tmp/rnd-evaluation.json"))
    args = parser.parse_args()
    load_dotenv(".env")
    cfg = AgentConfig.from_env()
    user_id = UUID(get_config()["TEST_USER_ID"])
    cases = {
        "mentor": (
            "Помоги подготовиться к встрече с наставником: посмотри мой прогресс адаптации "
            "и мои текущие задачи, найди наставника в команде и составь повестку встречи "
            "с вопросами и следующими шагами."
        ),
        "first_task": (
            f"Помоги начать задачу {args.issue_key}: прочитай её, найди инструкции по "
            "разработке и проверке таких изменений, посмотри к кому в моей команде "
            "обратиться и составь пошаговый план работы."
        ),
        "compound": (
            f"Прочитай задачу {args.issue_key}, найди подходящие инструкции и составь "
            "план её выполнения. Затем посмотри мой прогресс адаптации и наставника "
            "в команде: подготовь повестку встречи, чтобы обсудить обучение и эту задачу."
        ),
        "documents": "Нужен ли Tech Design Review для каждого Pull Request? Объясни по документам.",
    }
    results = []
    for name, question in cases.items():
        if args.case and name != args.case:
            continue
        model = MeasuredModel(cfg)
        agent = Agent(cfg, llm=model, user_id=user_id,
                      jira_factory=lambda budget: jira_for_demo_user(user_id, user_id, budget))
        started = monotonic()
        result = {"case": name, "question": question}
        try:
            answer = agent.answer(question, [])
            result["answer"] = answer.model_dump(mode="json")
            result["execution_passed"] = (
                answer.status == "answered"
                and all(task.state == "complete" for task in answer.task_results)
                and monotonic() - started < 120
            )
        except AgentError as error:
            result.update(error=error.code, execution_passed=False)
        result.update(seconds=round(monotonic() - started, 3), model_calls=model.calls)
        results.append(result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: result[k] for k in
                          ("case", "seconds", "execution_passed", "model_calls")},
                         ensure_ascii=False), flush=True)
    return 0 if all(r["execution_passed"] for r in results) else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())

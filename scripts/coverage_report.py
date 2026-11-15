"""Combine Python and web line counts into one Markdown report."""

import json
from pathlib import Path


def python_lines(files, *packages):
    summaries = [
        file["summary"]
        for path, file in files.items()
        if Path(path).parts[0] in packages
    ]
    return (
        sum(summary["covered_lines"] for summary in summaries),
        sum(summary["num_statements"] for summary in summaries),
    )


def main():
    output = Path("tmp")
    python = json.loads((output / "coverage-python.json").read_text(encoding="utf-8"))
    web = json.loads(Path("web/coverage/coverage-summary.json").read_text(encoding="utf-8"))
    web_lines = web["total"]["lines"]
    blocks = [
        ("Приложение (включая contracts)", python_lines(python["files"], "app", "contracts")),
        ("Агент", python_lines(python["files"], "agent")),
        ("Веб", (web_lines["covered"], web_lines["total"])),
    ]
    if any(total == 0 for _, (_, total) in blocks):
        raise SystemExit("Отсутствуют данные покрытия одного из блоков.")

    covered = sum(count for _, (count, _) in blocks)
    total = sum(count for _, (_, count) in blocks)
    rows = [
        "# Покрытие строк",
        "",
        "| Блок | Покрыто | Всего | Покрытие |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, (count, size) in [*blocks, ("**Всего**", (covered, total))]:
        rows.append(f"| {label} | {count} | {size} | {100 * count / size:.2f}% |")
    reached = "достигнут" if 100 * covered > 80 * total else "не достигнут"
    rows.extend(["", f"Общий порог выше 80% {reached}."])
    report = "\n".join(rows) + "\n"
    (output / "coverage-report.md").write_text(report, encoding="utf-8")
    print(report, end="")


if __name__ == "__main__":
    main()

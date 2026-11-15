#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
coverage_python="${COVERAGE_PYTHON:-.venv/bin/python}"
mkdir -p tmp
rm -f tmp/coverage-report.md
export COVERAGE_FILE=tmp/project.coverage
bash scripts/with_test_postgres.sh "$coverage_python" -m pytest tests/application tests/agent \
    --cov=app --cov=agent --cov=contracts --cov-report=json:tmp/coverage-python.json
npm --prefix web run test:coverage -- --coverage.thresholds.lines=0
"$coverage_python" scripts/coverage_report.py

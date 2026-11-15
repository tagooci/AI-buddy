#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
agent_test_python="${AGENT_TEST_PYTHON:-.venv/bin/python}"
"$agent_test_python" -m pip show pytest-cov >/dev/null
mkdir -p tmp
export COVERAGE_FILE=tmp/agent.coverage
bash scripts/with_test_postgres.sh "$agent_test_python" -m pytest tests/agent \
    --cov=agent --cov-report=term-missing --cov-report=xml:tmp/agent-coverage.xml \
    --cov-precision=2

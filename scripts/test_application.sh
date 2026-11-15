#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
app_test_python="${APP_TEST_PYTHON:-.venv/bin/python}"
"$app_test_python" -m pip show pytest-cov >/dev/null

mkdir -p tmp
export COVERAGE_FILE=tmp/application.coverage
bash scripts/with_test_postgres.sh "$app_test_python" -m pytest tests/application \
    --cov=app --cov-report=term-missing --cov-report=xml:tmp/application-coverage.xml \
    --cov-precision=2 --cov-fail-under=80.01

# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS frontend
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-slim-bookworm AS backend-deps
WORKDIR /build
COPY pyproject.toml ./
RUN python -m venv /opt/venv
RUN /opt/venv/bin/python - <<'PY'
import subprocess
import sys
import tomllib
from pathlib import Path

project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
subprocess.run(
    [sys.executable, "-m", "pip", "install", "--no-cache-dir", "torch",
     "--index-url", "https://download.pytorch.org/whl/cpu"],
    check=True,
)
subprocess.run(
    [sys.executable, "-m", "pip", "install", "--no-cache-dir",
     *project["dependencies"], *project["optional-dependencies"]["server"],
     *project["optional-dependencies"]["rerank"]],
    check=True,
)
PY

FROM python:3.13-slim-bookworm AS runtime
WORKDIR /srv/ai-buddy
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WEB_DIST=/srv/ai-buddy/web/dist
COPY --from=backend-deps /opt/venv /opt/venv
COPY --from=frontend /web/dist ./web/dist
COPY app/ ./app/
COPY agent/ ./agent/
COPY contracts/ ./contracts/
COPY migrations/ ./migrations/
COPY data/ ./data/
EXPOSE 8000
CMD ["sh", "-ec", "flask --app app.app db upgrade && python -m agent.ingestion.index --data data/playbook --source-base-url \"${INDEX_SOURCE_BASE_URL:-http://127.0.0.1:8000/knowledge}\" && exec gunicorn --bind 0.0.0.0:8000 --workers 1 --threads 8 'app.wsgi:create_app()'"]

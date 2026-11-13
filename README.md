# AI-buddy

## Docker

```bash
docker compose up -d --build
```

[Открыть чат](http://127.0.0.1:8000)

## Локальная разработка

### Подготовка из корня проекта

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,rerank]'
npm --prefix web ci
```

### Терминал 1 — БД и backend

```bash
source .venv/bin/activate
docker compose up -d --wait db
flask --app app.app db upgrade
flask --app app.wsgi run --debug
```

### Терминал 2 — фронтенд

```bash
npm --prefix web run dev
```

[Открыть чат](http://127.0.0.1:5173)

## Схема агента

[Граф обработки вопросов: RAG, история, команда и Jira](docs/agent-architecture.md).
Для чтения Jira заполните `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` в `.env`;
дополнительные настройки описаны в `.env.example`. После изменения `.env`
перезапустите backend.

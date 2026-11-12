# AI-buddy

## Запуск в Docker

```bash
docker compose up --build
```

[Открыть чат](http://127.0.0.1:8000)

Compose запускает один контейнер приложения с Flask и собранным React и отдельный
контейнер PostgreSQL с pgvector. Приложение подключается к `db:5432` по внутренней
сети Compose и применяет миграции перед запуском HTTP-сервера. Данные БД хранятся
в томе `postgres_data`.

При необходимости задайте `APP_PORT`, `POSTGRES_DB`, `POSTGRES_USER` и
`POSTGRES_PASSWORD` в `.env`. `POSTGRES_PORT` задаёт порт PostgreSQL для
подключений с хоста.

## Локальная разработка с Vite

### Подготовка из корня проекта

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
npm --prefix web ci
```

### Терминал 1 — БД и backend

```bash
source .venv/bin/activate
docker compose up -d --wait db
flask --app app.app db upgrade
flask --app app.app run --debug
```

### Терминал 2 — фронтенд

```bash
npm --prefix web run dev
```

[Открыть чат](http://127.0.0.1:5173)

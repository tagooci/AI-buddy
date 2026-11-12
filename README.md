# AI-buddy

## Подготовка из корня проекта

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
npm --prefix web ci
```

## Терминал 1 — БД и backend

```bash
source .venv/bin/activate
docker compose up -d --wait db
flask --app app.app db upgrade
flask --app app.wsgi run --debug
```

При запуске через `app.wsgi` приложение сверяет задачи стажёра с
`contracts/seed/inter_checklist.json`, а демо-команду с `contracts/seed/team.json`.
Оно добавляет недостающие записи, обновляет изменённые поля по ID и связывает
Александра с `TEST_USER_ID`. Записи, отсутствующие в JSON, и отметки о выполнении
сохраняются.
Будущий контейнер приложения должен запускать `app.wsgi:create_app()` после миграций.

## Терминал 2 — фронтенд

```bash
npm --prefix web run dev
```

[Открыть чат](http://127.0.0.1:5173)

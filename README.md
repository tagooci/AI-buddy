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



## Чек-лист Backend

Вторая вкладка содержит 32 пункта из исходной таблицы:
https://docs.google.com/spreadsheets/d/1qKFqOzfSZ2jEz57jBSmq7rukDXi_tRfWohgemViceV0/edit?gid=0
Снимок каталога: `contracts/seed/backend_checklist.json`; импорт выполняет миграция
`0011`. Периоды: две недели, первый/второй/третий месяц и после трёх месяцев.
Содержимое не синхронизируется с Google Sheets автоматически.

API использует `?track=backend` для GET `/api/adaptation` и PATCH
`/api/adaptation/tasks/{id}`. Без track работает существующая адаптация.
Прогресс пользователя хранится раздельно благодаря отдельным ID пунктов;
исходные отметки не меняются. Иллюстрация: `web/public/backend-progress.png`.

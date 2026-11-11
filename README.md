# AI-buddy

## Требования

- Python 3.12 или новее.
- Запущенный Docker с Docker Compose.

## Запуск

Все команды выполняются из корня репозитория.

### 1. Подготовьте Python-окружение

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

### 2. Заполните настройки

Создайте `.env` по шаблону [.env.example](.env.example) и заполните своими
локальными значениями. Если файл уже заполнен, используйте его.

Укажите `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`
и соответствующий им `DATABASE_URL` в формате:

```text
postgresql+psycopg://USER:PASSWORD@localhost:PORT/DB
```

`TEST_USER_ID`, `PROCESSING_TIMEOUT_SECONDS` и `AGENT_HISTORY_LIMIT` можно
оставить пустыми — приложение использует значения по умолчанию.

### 3. Запустите PostgreSQL

```bash
docker compose up -d --wait db
```

### 4. Примените миграции и запустите Flask

```bash
flask --app app.app db upgrade
flask --app app.app run --debug
```

При последующих запусках активируйте `.venv` и выполните шаги 3–4.

## Остановка

Остановите Flask сочетанием `Ctrl+C`, затем остановите БД:

```bash
docker compose stop db
```

Данные БД сохраняются в Docker-томе.

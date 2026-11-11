# AI-buddy

Flask-бэкенд помощника для стажёров. На текущем этапе настроены приложение,
PostgreSQL с pgvector, модели SQLAlchemy и начальная миграция.
История сообщений и вызов агента ещё не реализованы.

## Требования

- Python 3.12 или новее.
- Запущенный Docker с Docker Compose.

## Локальный запуск

Из корня репозитория:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Создайте в корне проекта файл `.env` и заполните его по шаблону `.env.example`
своими локальными настройками. Если `.env` уже заполнен, используйте его.

Параметры `POSTGRES_*` и `DATABASE_URL` должны соответствовать друг другу.
Формат строки подключения: `postgresql+psycopg://USER:PASSWORD@localhost:PORT/DB`.
Flask CLI и Docker Compose читают `.env` из корня проекта.
Файл с секретами `.env` не добавляется в Git.

```bash
docker compose up -d --wait db
flask --app app.app db upgrade
flask --app app.app run --debug
```

Проверка приложения: <http://127.0.0.1:5000/api/health>.
Ожидаемый ответ: `{"status": "ok"}`. Эта ручка проверяет работу Flask, а не БД.

Проверка состояния схемы:

```bash
flask --app app.app db current
flask --app app.app db check
```

## Изменения моделей

После изменения моделей создайте миграцию, проверьте сгенерированный файл,
затем примените её:

```bash
flask --app app.app db migrate -m "Describe schema change"
flask --app app.app db upgrade
```

Каталог `migrations/` хранится в Git. На другом компьютере достаточно
`db upgrade`; повторно выполнять `db init` и создавать начальную миграцию не нужно.
Расширение `vector` включается начальной миграцией, а также init-скриптом Docker.
Размерность embeddings ещё не выбрана: поле пока имеет тип `VECTOR` без размерности.

## Остановка БД

```bash
docker compose stop db
```

Данные сохраняются в Docker-томе `ai-buddy_postgres_data`.
Изменение пароля в `.env` не меняет пароль уже созданного пользователя БД.

## Проверка стиля

```bash
ruff check app migrations
ruff format --check app migrations
```

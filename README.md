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




## Тесты агента

```bash
bash scripts/test_agent.sh
```

Скрипт поднимает одноразовую PostgreSQL с pgvector, применяет миграции и сохраняет
отчёт по пакету `agent` в `tmp/agent-coverage.xml`. Тестовые сценарии используют
синтетические документы и ответы поставщиков. Ключи доступа к внешним сервисам
и скачивание моделей не требуются.

## Общее покрытие приложения, агента и веба

После установки Python-зависимостей с `.[dev]` и веб-зависимостей через
`npm --prefix web ci` выполните из корня проекта:

```bash
bash scripts/test_coverage.sh
```

Команда запускает оба Python-блока на одноразовой PostgreSQL и веб-тесты на Vitest.
Сводка по всем трём блокам сохраняется в `tmp/coverage-report.md`.
Общий процент рассчитывается по сумме покрытых и исполняемых строк в
`app`, `agent`, `contracts` и `web/src`. Статус порога выше 80% отображается
в отчёте. Отдельные команды блоков по-прежнему доступны.

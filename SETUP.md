# Запуск AI-buddy

Инструкция рассчитана на локальный запуск с Docker Desktop и Ollama на хосте. Docker Compose запускает приложение и PostgreSQL с pgvector. Для проверки Playbook нужны обе модели Ollama, для сценариев с Jira и GitHub — доступные тестовые интеграции.

## 1. Заполните `.env`

Из корня репозитория создайте файл из [шаблона](.env.example), если его ещё нет:

```bash
test -f .env || cp .env.example .env
```

Отредактируйте значения в существующих блоках. Эта локальная копия инструкции содержит токены. Перед коммитом или передачей файла очистите значения `GITHUB_DEMO_TOKEN` и `JIRA_API_TOKEN`. Учётные данные для проверки передавайте отдельно через согласованный закрытый канал.

### PostgreSQL и демопрофиль

```dotenv
POSTGRES_DB=ai_buddy
POSTGRES_USER=ai_buddy
POSTGRES_PASSWORD=ai_buddy
POSTGRES_PORT=5432
DATABASE_URL=postgresql+psycopg://ai_buddy:ai_buddy@127.0.0.1:5432/ai_buddy
APP_PORT=8000
TEST_USER_ROLE=intern
PROCESSING_TIMEOUT_SECONDS=120
AGENT_HISTORY_LIMIT=20
```

- **Flask на хосте** подключается по `DATABASE_URL`. В примере это PostgreSQL на `127.0.0.1:5432` с пользователем, паролем и именем базы из блока выше. Запустите базу командой `docker compose up -d --wait db`, затем используйте [команды локальной разработки](README.md#локальная-разработка).
- **Flask внутри Docker Compose** подключается к `db:5432`. Compose устанавливает `POSTGRES_HOST=db`, и приложение строит URL из `POSTGRES_DB`, `POSTGRES_USER` и `POSTGRES_PASSWORD`.
- **Если порт `5432` на хосте занят**, выберите, например, `POSTGRES_PORT=5433`. Для Flask на хосте укажите тот же порт в `DATABASE_URL`. Внутри Compose используется порт `5432`.

Пустой `TEST_USER_ID` использует штатный демопрофиль. `ADAPTATION_START_DATE` задаёт дату начала при первом открытии плана этим профилем.

### Модели Ollama

```dotenv
AGENT_LLM_BASE_URL=http://host.docker.internal:11434/v1
AGENT_LLM_MODEL=gemma4:12b
AGENT_LLM_API_KEY=
AGENT_EMBEDDING_BASE_URL=http://host.docker.internal:11434/v1
AGENT_EMBEDDING_MODEL=qwen3-embedding:0.6b
AGENT_EMBEDDING_DIMENSIONS=1024
AGENT_EMBEDDING_API_KEY=
AGENT_PROFILE=medium
AGENT_QUERY_REWRITE_ENABLED=false
AGENT_STRUCTURED_OUTPUTS=false
AGENT_LLM_REASONING_EFFORT=none
AGENT_LLM_MAX_TOKENS=1200
AGENT_HISTORY_MAX_CHARS=1000
```

`host.docker.internal` позволяет контейнеру Docker Desktop обратиться к Ollama на хосте. Для Flask, запущенного на хосте, используйте `http://127.0.0.1:11434/v1` в обеих переменных URL. Ключи локальному Ollama не нужны. Профиль `medium` включает отдельный реранкер, веса которого могут скачаться при первом поиске. Для запуска без реранкера установите `AGENT_PROFILE=weak`. Смена embedding-модели для уже загруженного корпуса требует переиндексации существующих векторов. [Сетевые настройки Docker Desktop](https://docs.docker.com/desktop/features/networking/networking-how-tos/) · [API Ollama](https://docs.ollama.com/api/openai-compatibility)

### GitHub

Для проверки можно начать с публичного репозитория из `.env.example`. Для другого репозитория подставьте его `owner/repo` и логин автора, у которого там есть тестовые PR.

```dotenv
GITHUB_DEMO_REPOSITORY=Sqizeeeeee/AI-buddy-test-repo-service1
GITHUB_DEMO_AUTHOR=Sqizeeeeee
GITHUB_DEMO_SERVICE="сервис заметок"
GITHUB_DEMO_TOKEN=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
```

[Сценарии GitHub](docs/github-integration.md)

### Jira Cloud и Jira Service Management

Этот блок заполняется для просмотра задач Jira и оформления тестовой заявки. Используйте отдельную тестовую учётную запись, которой доступны только демонстрационные данные и операции.

```dotenv
JIRA_BASE_URL=https://your-demo-site.atlassian.net
JIRA_EMAIL=demo-account@example.com
JIRA_API_TOKEN=ATATT3xFfGF0fHFFJgdPAYs_GTheVvX1pE3c3HgxxCGCHzDx0LBDbIUzsz2Z_4Josc0ewb68EQALJtuYhTB42al7WBLrIJLoLA6BAmu60VWDXbjPUGzKrqCMn6fegXb4hhfKZIp1gmkpj4yH2EywELA27Ct7-vBrM3OBZGhIUS9bosoUJypASNc=BDDA1AA0
JIRA_CLOUD_ID=
JIRA_BOARD_ID=
JIRA_ACCOUNT_ID=
JIRA_REQUEST_TIMEOUT=20

JIRA_LEAVE_SERVICE_DESK_ID=
JIRA_LEAVE_REQUEST_TYPE_ID=
JIRA_LEAVE_MANAGER_ACCOUNT_ID=
JIRA_LEAVE_KIND_FIELD=
JIRA_LEAVE_START_FIELD=
JIRA_LEAVE_END_FIELD=
JIRA_LEAVE_MANAGER_FIELD=
```
пример:

```dotenv

JIRA_BASE_URL='https://vladimiroleynyk.atlassian.net'
JIRA_EMAIL='vladimiroleynyk@gmail.com'
JIRA_CLOUD_ID='19da505f-07ee-42e5-83d4-d582ffaa4cac'
JIRA_BOARD_ID=1
JIRA_API_TOKEN='ATATT3xFfGF0fHFFJgdPAYs_GTheVvX1pE3c3HgxxCGCHzDx0LBDbIUzsz2Z_4Josc0ewb68EQALJtuYhTB42al7WBLrIJLoLA6BAmu60VWDXbjPUGzKrqCMn6fegXb4hhfKZIp1gmkpj4yH2EywELA27Ct7-vBrM3OBZGhIUS9bosoUJypASNc=BDDA1AA0'
JIRA_ACCOUNT_ID=''
JIRA_REQUEST_TIMEOUT=20

JIRA_LEAVE_SERVICE_DESK_ID=1
JIRA_LEAVE_REQUEST_TYPE_ID=4
JIRA_LEAVE_MANAGER_ACCOUNT_ID=qm:f6b3670e-0644-4a5d-97fc-225a966fd73b:7cfdb389-3d63-4dc0-8ffd-d3ace77b4b98
JIRA_LEAVE_KIND_FIELD=customfield_10054
JIRA_LEAVE_START_FIELD=customfield_10055
JIRA_LEAVE_END_FIELD=customfield_10056
JIRA_LEAVE_MANAGER_FIELD=customfield_10057
```

- `JIRA_BASE_URL` — адрес тестового сайта Jira. Для токена со scopes укажите `JIRA_CLOUD_ID` этого сайта. Приложение будет отправлять запросы через шлюз Atlassian.
- `JIRA_BOARD_ID` и `JIRA_ACCOUNT_ID` необязательны. Пустой ID доски позволяет искать по доступным задачам сайта. Пустой ID аккаунта означает, что «мои задачи» относятся к владельцу токена.
- Для заявок укажите числовые ID портала и типа заявки, ID тестового согласующего и четыре ID полей вида `customfield_12345` из формы. Учётная запись должна иметь права читать нужные задачи и форму JSM и создавать заявки в тестовом портале.
- Срок действия токена ограничивает время доступа. До истечения срока доступны операции, разрешённые токену и учётной записи. Используйте минимальные scopes и права на тестовом сайте, проверьте их на демоданных и отзовите токен после проверки.

[Настройка Jira в проекте](docs/jira-integration.md) · [Токены Atlassian](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account) · [Права для создания заявки JSM](https://developer.atlassian.com/cloud/jira/service-desk/rest/api-group-request/#api-rest-servicedeskapi-request-post)

## 2. Запустите Ollama и скачайте модели

Откройте приложение Ollama на хосте или запустите `ollama serve` в отдельном терминале, если сервер ещё не работает. Затем выполните:

```bash
ollama pull gemma4:12b
ollama pull qwen3-embedding:0.6b
ollama list
curl -fsS http://127.0.0.1:11434/api/tags
```

Обе модели должны быть в списке. Оставьте Ollama запущенной на время работы чата. [Gemma 4](https://ollama.com/library/gemma4:12b) · [Qwen3 Embedding](https://ollama.com/library/qwen3-embedding:0.6b)

## 3. Запустите приложение

Из корня репозитория:

```bash
docker compose up -d --build
docker compose logs -f app
```

При первом запуске контейнер применяет миграции и индексирует материалы из `data/playbook` через Ollama. Дождитесь сообщения о запуске Gunicorn. `Ctrl+C` завершает просмотр логов. Затем проверьте:

```bash
docker compose ps -a
curl -fsS http://127.0.0.1:8000/api/health
```

После ответа `{"status":"ok"}` откройте [чат](http://127.0.0.1:8000). Если меняли `APP_PORT`, подставьте свой порт в адрес чата и команду проверки. Если контейнер завершился, причину покажет `docker compose logs --tail 80 app`.

Проверка Jira с конфигурацией из контейнера выполняет чтение профиля и полей формы:

```bash
docker compose exec app python -m agent.jira_cli myself
docker compose exec app python -m agent.jira_leave_cli fields
```

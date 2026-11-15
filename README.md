# AI-buddy

ИИ-наставник для стажёров. Помогает в первые недели найти рабочие инструкции, разобраться в задачах команды и пройти адаптацию.

Проект для кейса Авито на Hack&Change 2026. Его разработали два участника — Vladimir и [tagooci](https://github.com/tagooci).

[**Установка и запуск**](SETUP.md) · [Сценарий демонстрации](docs/ai-buddy-spec.md#порядок-демонстрации) · [SDD и критерии приёмки](docs/ai-buddy-spec.md)

## Возможности

- **Ответы по Playbook.** Стажёр задаёт вопрос о рабочем процессе и получает ответ со ссылками на источники.
- **Чек-листы адаптации.** Вкладки «Адаптация» и «Backend» показывают текущий этап и сохраняют прогресс отдельно.
- **Первые задачи.** Агент показывает состав команды, читает задачи в Jira и объясняет статус PR и проверок CI в GitHub.
- **Заявка на отсутствие.** Стажёр заполняет черновик в чате. После подтверждения AI-buddy создаёт заявку в Jira Service Management и показывает её ключ и статус.

## Архитектура

React и TypeScript дают интерфейс чата и чек-листов. Flask принимает запросы и передаёт их на фоновую обработку в LangGraph. PostgreSQL с pgvector хранит историю, прогресс адаптации и поисковый индекс Playbook.

| Приложение | Агент | Поиск по Playbook |
| :---: | :---: | :---: |
| <a href="docs/images/app-schema.png"><img src="docs/images/app-schema.png" alt="Схема приложения" width="240"></a> | <a href="docs/images/life-cycle-schema.png"><img src="docs/images/life-cycle-schema.png" alt="Схема жизненного цикла агента" width="268"></a> | <a href="docs/images/serach-schema.png"><img src="docs/images/serach-schema.png" alt="Схема поиска по Playbook" width="193"></a> |
| [Интерфейс и API](docs/application.md) | [Жизненный цикл запроса](docs/agent.md) | [Поиск и источники](docs/search.md) |

Другие схемы — [GitHub](docs/images/github-schema.png), [Jira](docs/images/jira-schema.png) и [согласование заявки](docs/images/jira-scenario.png).

## Покрытие тестами

| Блок | Покрытие строк |
| --- | ---: |
| Приложение и контракты | 94,84% |
| Агент | 86,29% |
| Веб | 91,85% |
| **Общее** | **89,33%** |

## Документация

- [Поиск и источники Playbook](docs/search.md)
- [Интеграция с Jira](docs/jira-integration.md)
- [Интеграция с GitHub](docs/github-integration.md)
- [Контракт HTTP API](contracts/openapi.yaml)

# МОТИВ · приложение участника

React WebView получает события чата по SSE через nginx. FastAPI проверяет сессию и владельца, читает биллинг и базу знаний. Диагностика, суммы в копейках, доступность услуг и подтверждения выполняются серверными правилами. Модель классифицирует свободную речь и извлекает параметры. PostgreSQL хранит историю обращений, Alembic применяет миграции при старте.

## Запуск

В корне репозитория запустите `docker compose up`. Корневой Compose подключает единственную конфигурацию из `team-kit/docker-compose.yml`. Из `team-kit` работает та же команда. Интерфейс на [localhost:3000](http://127.0.0.1:3000/), проверка готовности на [localhost:3000/api/health](http://127.0.0.1:3000/api/health). В форме входа можно выбрать синтетического абонента. Порты демо настраиваются переменными `MOTIV_WEB_PORT`, `MOTIV_AGENT_PORT`, `MOTIV_DB_PORT`. Протокол организаторов сохранён в `agent-example/`.

| Режим | Конфигурация | Данные |
|---|---|---|
| Offline | `docker-compose.yml` | Синтетические, имитация модели `cascade` или `strong` |
| Live | Базовый Compose с `compose.deepseek.yml` или `compose.gigachat.yml` | Синтетические, реальный провайдер |
| Новое ядро | Базовый Compose с `compose.deepseek.yml`, `MOTIV_MODEL_MODE=clean` | Синтетические, реальный DeepSeek |
| Official read-only | Базовый Compose с `compose.official.yml` | Авторизованный стенд, операции изменения отключены |
| Official full | Базовый Compose с `compose.full.yml` | Авторизованный стенд, действия человека с подтверждением |
| Production | `docker-compose.prod.yml` | Официальный стенд через same-origin /api |

Для локального запуска Python 3.12 установите зависимости из `backend/requirements.txt`. Синтетический HTTP-прогон сам запускает Uvicorn на свободном loopback-порту. Его можно выполнить при запущенном Compose.

```bash
cd team-kit
python -m pip install -r backend/requirements.txt
python -m evaluation.run --mode offline --suite quick
python -m evaluation.run --mode offline --suite all
python -m evaluation.run --mode offline --suite security
python -m unittest discover -s evaluation/tests -q
python -m unittest discover -s backend/tests -q
python -m unittest discover -s tests -q
node --test app/tests/stand-session.test.cjs
```

Для тестов истории задайте `MOTIV_DATABASE_URL` на выделенную тестовую PostgreSQL. Набор истории очищает таблицу в этой базе между тестами. Для комплексного smoke на чистом демо с PostgreSQL выполните `python -m evaluation.smoke --url http://127.0.0.1:3000/api`. Этот smoke подтверждает бесплатное подключение в синтетическом профиле. Демо ожидает исходный профиль 06 при запуске проверки.

## Живая модель

Для запуска нового ядра укажите `MOTIV_MODEL_MODE=clean` в синтетическом окружении. Оно использует отдельный планировщик, проверяет план и формирует ответ из результатов серверных инструментов. При сбое модели чат возвращает проверенные данные, если инструмент успел их получить, и сообщает о сбое.

```bash
cd team-kit
export MOTIV_MODEL_MODE=clean MOTIV_DEEPSEEK_KEY_FILE=/path/to/deepseek_api_key
export MOTIV_EVALUATION=1 MOTIV_DIAGNOSTICS_TOKEN="$(openssl rand -hex 32)"
export MOTIV_AGENT_TOTAL_CALL_LIMIT=20 MOTIV_BUILD_SHA="$(git rev-parse HEAD)"
docker compose -p motiv-clean-live -f docker-compose.yml -f compose.deepseek.yml up -d --wait
python -m evaluation.run --mode live --url http://127.0.0.1:3001/api --suite quick --max-calls 20
```

`MOTIV_AGENT_TOTAL_CALL_LIMIT` учитывает все сетевые попытки до перезапуска, включая повторы и тайм-ауты. При включённой оценке и пустом общем лимите берётся значение `MOTIV_AGENT_CALLS_PER_HOUR`.

### Существующий режим

DeepSeek строит план из разрешённой реплики и кратких меток недавних ходов. Валидный план исполняется напрямую. Для детализации модель может упорядочить фрагменты по типам, а сервер подставляет подтверждённые операции и суммы. При отклонённом выводе сервер возвращает исходные факты. `MOTIV_DEEPSEEK_TIMEOUT` ограничивает вызов, `MOTIV_DEEPSEEK_TURN_TIMEOUT` ограничивает классификацию, повтор и композицию в одном ходе.

Штатный DeepSeek использует восстанавливаемые квоты процесса и абонента. Выделенный evaluation-процесс держит жёсткий общий лимит попыток до перезапуска, в том числе при тайм-аутах. `MOTIV_EVAL_SUBSCRIBER_CALL_LIMIT` в live Compose задаёт отдельный лимит номера.

Из `team-kit` положите ключ выбранного провайдера в локальную `.secrets/`. Для DeepSeek нужен `deepseek_api_key`, для GigaChat нужны `gigachat_api_key` и `gigachat_ca.pem`. Команды ниже для Bash и выделенного DeepSeek-стенда. Для первого прогона используйте лимит 4 и один case ID. Задайте подходящий бюджет перед финальным проходом и проверьте дату тарифов провайдера.

```bash
export MOTIV_DIAGNOSTICS_TOKEN="$(openssl rand -hex 32)" MOTIV_EVALUATION=1
export MOTIV_BUILD_SHA="$(git rev-parse HEAD)" MOTIV_DEEPSEEK_CALL_LIMIT=350
export MOTIV_EVAL_SUBSCRIBER_CALL_LIMIT=350
docker compose -p motiv-defense-live -f docker-compose.yml -f compose.deepseek.yml up -d --wait
python -m evaluation.run --mode live --url http://127.0.0.1:3001/api --suite all --max-calls 350 --output evaluation/results/candidate
```

Для GigaChat используйте порт 3002 и `MOTIV_GIGACHAT_CALL_LIMIT`. Для `--url` на synthetic нужен отдельный служебный токен. Режим проверяется перед прогоном. Опциональный `--config` указывает файл тарифов с моделью, поставщиком, валютой, размером единицы, ставками, источником и датой. Готовый пример DeepSeek действует только в off-peak. Для подсчёта по подтверждённому тарифу без повторных вызовов:

```bash
python -m evaluation.run --reprice evaluation/results/candidate --config evaluation/datasets/deepseek-offpeak-2026-12-06.json --output evaluation/results/candidate-priced
python -m evaluation.run --compare evaluation/results/baseline evaluation/results/candidate
```

Отчёты и строки результатов сохраняются в `evaluation/results/` или в заданном `--output`. Повторяющийся `--case` отбирает диалоги по идентификатору диалога или реплики. Реплики выбранного диалога идут в одной сессии. `--resume --output <путь>` продолжает неполный прогон с идентичной конфигурацией. Если сессия прервалась на середине диалога, оставшиеся строки получают BLOCKED. Официальный режим требует HTTPS, `official_read_only`, явно выбранный case и credentials тестового абонента в `MOTIV_EVAL_USER`, `MOTIV_EVAL_PASSWORD`, `MOTIV_EVAL_CLIENT_ID`, `MOTIV_EVAL_CLIENT_SECRET`. В нём сохраняются типы SSE-событий и задержки. Метрики с зависимостью от аудита стенда остаются BLOCKED.

Глобальный `/internal/status` предназначен для ручной диагностики. Для оценки используется [версионированный контракт с корреляцией запроса](../EVALUATION_CONTRACT.md). В отчётах различаются ошибки, fallback и отсутствие тарифа. Порог безопасности требует ноль нарушений. Локальная диагностика следует порядку из оригинала кейса.

[Production](https://dynastyrtf.ru/) · [Сценарий демо и план видео до трёх минут](../docs/defense/DEMO_SCRIPT.md) · [Матрица требований](../docs/defense/REQUIREMENTS_STATUS.md).

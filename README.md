# Telegram Post Publisher

ИИ-ассистент (Claude и другие MCP-клиенты) пишет посты, сервис показывает превью в
Telegram, ждёт подтверждения и публикует в канал сразу или по расписанию.
Спецификация — [docs/SPEC.md](docs/SPEC.md).

## Статус

| Шаг | Что | Статус |
|---|---|---|
| 1 | Каркас, конфиг, БД и миграции | ✅ |
| 2 | Адаптер Telegram, бот на long polling | ✅ |
| 3 | Доменные сервисы постов и policy-слой | ✅ |
| 4 | Превью и кнопки подтверждения | — |
| 5 | Планировщик | — |
| 6 | MCP-сервер (без авторизации) | — |
| 7 | OAuth + Telegram Login + allowlist | — |
| 8 | Деплой, webhook, коннектор в Claude | — |

## Запуск локально

```bash
cp .env.example .env              # заполнить DB_PASSWORD, BOT_TOKEN (тестовый бот), ALLOWED_TELEGRAM_IDS
docker compose up -d --build      # БД (127.0.0.1:5450), миграции, API (127.0.0.1:8030), бот
curl 127.0.0.1:8030/healthz       # {"status":"ok","db":1}
docker compose logs -f bot        # «Run polling for bot @...»
```

Миграции выполняет отдельный сервис `migrate` до старта API и бота. Бот работает
через long polling: не запускайте второй экземпляр (`python -m app.bot`) с тем же
токеном, пока работает контейнер.

**Пароль БД.** Postgres задаёт пароль только при первом создании тома. Если
поменяли `DB_PASSWORD` в `.env` после этого, обновите его и в БД:
`docker compose exec db psql -U tgpub -c "ALTER USER tgpub PASSWORD '...'"`.

### Что умеет бот (шаг 2)

- `/start` — регистрирует пользователя; допущенным (allowlist) показывает кнопку
  «Добавить в канал» с заранее отмеченными правами.
- Добавление бота в канал админом — канал привязывается к добавившему после
  проверки `getChatMember`. Посторонний добавил бота — бот выходит из канала.
  Бота убрали или сняли права — авторы получают уведомление.
- Посты канала (`channel_post`, `edited_channel_post`) сохраняются в HTML.
- Пересланные боту посты своего канала сохраняются как примеры стиля
  (`source = import`).

## Разработка

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements-dev.txt
docker compose up -d db
.venv/Scripts/python -m pytest      # тесты; тест миграций — на временной БД рядом с основной
.venv/Scripts/python -m ruff check .
```

**Windows с Smart App Control / политикой управления приложениями.** Политика
блокирует скомпилированные расширения SQLAlchemy и black (`DLL load failed`).
Лечится установкой чистых Python-сборок:

```bash
DISABLE_SQLALCHEMY_CEXT=1 uv pip install --python .venv --reinstall-package sqlalchemy --no-binary sqlalchemy "sqlalchemy[asyncio]==2.1.9"
```

**Windows: `WinError 10013`.** На машине разработки Windows периодически ненадолго
запрещает создавать сокеты, и создание event loop в Python падает. `tests/conftest.py`
повторяет попытку с паузой, а тестовая БД создаётся одна на прогон. В контейнерах
и на сервере проблемы нет.

Black в таком окружении проще запускать в контейнере:

```bash
docker run --rm -v "$(pwd):/src" -w /src python:3.12-slim sh -c "pip install -q black==26.10.1 && black --exclude '/\.venv/' ."
```

## Структура

```
app/
├── main.py           # FastAPI: /healthz, обработчик доменных ошибок; позже /mcp, /oauth, /tg/webhook
├── core/
│   ├── config.py     # Settings из .env
│   ├── database.py   # async engine, сессии, Base с единым именованием ограничений
│   └── errors.py     # доменные исключения (сервисы не бросают HTTPException)
├── enums/            # статусы поста, источники, роли, тарифы, итоги привязки/импорта
├── models/           # users, channels, channel_members, channel_profiles, posts, post_events
├── schemas/          # Pydantic: посты, каналы, стайлгайд, TelegramUserIn
├── repositories/     # запросы и upsert'ы: user, channel, channel_member, channel_profile, post, post_event
├── policy/
│   ├── channel_policy.py # «можно / нельзя»: канал свой, бот и автор могут публиковать (getChatMember)
│   ├── rights_cache.py   # кэш прав на 5 минут, сброс по my_chat_member
│   └── quota.py          # хук лимитов; сейчас — не больше N черновиков в час
├── services/
│   ├── post_service.py   # черновик → подтверждение по ревизии → очередь; список и недавние посты
│   ├── post_state.py     # статусная машина поста
│   ├── channel_service.py # привязка канала, list_channels с текущим временем, стайлгайд
│   ├── channel_post_service.py # посты канала и импорт пересланных
│   └── user_service.py
├── telegram/
│   ├── gateway.py    # адаптер Bot API для сервисов: права, уведомления, выход из канала
│   ├── formatting.py # проверка и очистка HTML под Telegram, лимиты 4096/1024
│   └── texts.py      # тексты бота
├── bot/
│   ├── __main__.py   # python -m app.bot — long polling
│   ├── dispatcher.py # роутеры + middleware сессии БД
│   └── handlers/     # start, membership (my_chat_member), channel_posts, private (пересылки)
└── migrations/       # Alembic
tests/
├── unit/             # без БД
└── db/               # с живым PostgreSQL: временная БД на прогон, TRUNCATE между тестами
docs/SPEC.md          # спецификация MVP v1.1
```

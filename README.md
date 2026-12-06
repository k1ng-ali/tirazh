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
| 4 | Превью и кнопки подтверждения | ✅ |
| 5 | Планировщик | ✅ |
| 6 | MCP-сервер (без авторизации) | ✅ |
| 7 | OAuth + Telegram Login + allowlist | ✅ |
| 8 | Деплой, webhook, коннектор в Claude | ✅ |
| 9 | Видео в постах, загрузка медиа боту (SPEC 1.2) | ✅ |
| 10 | Rich Message (SPEC 1.3) | ✅ |

## Запуск локально

```bash
cp .env.example .env              # заполнить DB_PASSWORD, BOT_TOKEN (тестовый бот), ALLOWED_TELEGRAM_IDS
docker compose up -d --build      # БД (127.0.0.1:5450), миграции, API (127.0.0.1:8030), бот, воркер
curl 127.0.0.1:8030/healthz       # {"status":"ok","db":1}
docker compose logs -f bot        # «Run polling for bot @...»
docker compose logs -f worker     # «Scheduler worker started as @...»
```

Миграции выполняет отдельный сервис `migrate` до старта API и бота. Бот работает
через long polling: не запускайте второй экземпляр (`python -m app.bot`) с тем же
токеном, пока работает контейнер.

### Планировщик (воркер)

`python -m app.worker` (сервис `worker` в compose) раз в 2 секунды забирает посты
`scheduled` с наступившим `publish_at` и подтверждённой текущей ревизией
(`approved_revision = revision`) и публикует их в канал:

- забор атомарный (`UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED)`):
  несколько воркеров не опубликуют пост дважды;
- перед отправкой — живая проверка прав автора и бота; отрисовка та же, что у превью;
- `429` — ждёт `retry_after` (суммарно до 5 минут), сеть / 5xx — до 3 попыток с
  паузой, отказ Telegram (нет прав, чат не найден) — сразу `failed`;
- успех — `published`, под превью кнопка «✅ Опубликован — открыть»; ошибка —
  `failed`, сообщение автору, под превью снова кнопки публикации;
- пост, застрявший в `publishing` дольше 10 минут (воркер упал посреди отправки),
  становится `failed` с просьбой проверить канал — повторно вслепую не отправляется.

Вне Docker: `.venv/Scripts/python -m app.worker` (с ботом не конфликтует — апдейты
воркер не получает).

### MCP-сервер

`/mcp` (Streamable HTTP, Python MCP SDK 2.x) — 12 инструментов из SPEC:
`list_channels`, `get_channel_profile`, `update_channel_profile`, `get_recent_posts`,
`create_draft`, `update_draft`, `publish_draft`, `schedule_draft`, `list_posts`,
`cancel_post`, `edit_published_post`, `list_uploads`. Описания и инструкции сервера написаны для ИИ:
порядок вызовов, разрешённые теги, лимиты, таймзона. Доменная ошибка возвращается
инструментом как JSON `{"error", "message", "hint"}`.

`/mcp` подключается, когда заданы `PUBLIC_BASE_URL` и `BOT_TOKEN`, и требует
OAuth-токен. Host-заголовок — только домен из `PUBLIC_BASE_URL` и localhost
(защита от DNS rebinding).

### Авторизация (OAuth 2.1)

По спецификации авторизации MCP. Эндпоинты отдаёт MCP SDK, хранилище и вход — наши:

| Маршрут | Что |
|---|---|
| `/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-authorization-server` | discovery |
| `/register` | динамическая регистрация клиентов (RFC 7591) |
| `/authorize` → `/oauth/login` | страница входа через Telegram Login |
| `/oauth/telegram` | проверка подписи виджета (`hash` по токену бота), allowlist, код |
| `/token`, `/revoke` | коды с PKCE (S256) → access (1 ч) + refresh (30 дней) с ротацией |

- В БД только SHA-256 хэши кодов, токенов и ссылок входа (`oauth_*`).
- Вход только для Telegram ID из `ALLOWED_TELEGRAM_IDS`; убрали ID из списка — токены
  перестают работать при следующем запросе.
- Виджет Telegram Login работает только на домене, заданном в BotFather (`/setdomain`),
  поэтому локально при `DEV_MODE=true` на странице входа есть кнопка
  «Войти как dev-пользователь» (`MCP_DEV_TELEGRAM_ID`).

Проверка через MCP Inspector (`PUBLIC_BASE_URL=http://127.0.0.1:8030`):

```bash
npx @modelcontextprotocol/inspector   # Streamable HTTP, URL: http://127.0.0.1:8030/mcp → Connect → вход
```

**Пароль БД.** Postgres задаёт пароль только при первом создании тома. Если
поменяли `DB_PASSWORD` в `.env` после этого, обновите его и в БД:
`docker compose exec db psql -U tgpub -c "ALTER USER tgpub PASSWORD '...'"`.

### Что умеет бот

- `/start` — регистрирует пользователя; допущенным (allowlist) показывает кнопку
  «Добавить в канал» с заранее отмеченными правами.
- Добавление бота в канал админом — канал привязывается к добавившему после
  проверки `getChatMember`. Посторонний добавил бота — бот выходит из канала.
  Бота убрали или сняли права — авторы получают уведомление.
- Посты канала (`channel_post`, `edited_channel_post`) сохраняются в HTML.
- Пересланные боту посты своего канала сохраняются как примеры стиля
  (`source = import`).
- Превью черновика в личке автора — точная копия будущего поста. Канал, ревизия,
  время и статус — на кнопках: «Опубликовать сейчас», «Подтвердить на …»,
  «Отменить». После правки превью обновляется на месте; кнопки старой ревизии
  не срабатывают.
- Медиа поста (`post_media`, одно на пост) — фото или видео:
  - по ссылке: сервис скачивает файл сам (только публичные адреса; фото
    JPG/PNG/WebP до 10 МБ, видео MP4 до 50 МБ);
  - загрузкой: автор присылает фото или видео боту в личку, бот отвечает
    «медиа #N» (`media_uploads`), ИИ берёт номер из `list_uploads` и передаёт
    `media=[{"upload_id": N}]`. Размер не ограничен — отправка идёт по `file_id`.
    Видео, присланное файлом, бот не принимает и просит прислать как видео.
- Фото: подпись до 1024 символов — фото с подписью; длиннее — текст с большим
  превью картинки сверху (только для фото по ссылке). Видео — `sendVideo`,
  подпись до 1024 символов. Файл загружается в Telegram один раз (при превью),
  дальше используется по `file_id`.
- **Rich Message** (`format="rich"` в `create_draft` / `update_draft`): заголовки,
  списки, таблицы, `<details>`, цитаты, до 50 фото и видео прямо в HTML
  (`<img src>`, `<video src>`, `src` — ссылка или `upload:N`), коллажи, кнопки-ссылки,
  до 32 768 символов. Сервис проверяет Rich HTML и лимиты Telegram, при отправке
  подставляет `tg://photo?id=mN` и передаёт файлы по `file_id` (после первого
  превью) или по ссылке. Превью и публикация — `sendRichMessage`, правка —
  `editMessageText(rich_message)`. Rich-посты канала сохраняются в Rich HTML,
  чтобы ИИ видел их стиль.
- Правка опубликованного поста (`PostService.edit_published_post`, MCP — шаг 6):
  текст или подпись меняются в канале на месте (нужно право бота «Редактирование
  сообщений»). Сменить вид сообщения (фото ↔ текст с превью) и само медиа
  нельзя.
- При `DEV_MODE=true`: `/testdraft [photo|long|rich]` — тестовый черновик в первый
  доступный канал; `/testedit <id> [photo|long|text|rich]` — правка черновика.

## Прод

Сервер dovtalab, адрес `https://tirazh.hashar.app`:

```
Cloudflare (Full strict) → nginx Dovtalab (deploy/nginx/tirazh.conf, сертификат *.hashar.app)
                        → tirazh-app:8000 (сеть dovtalab_web) → app (uvicorn, 1 воркер)
```

- `deploy/docker-compose.prod.yml` — db, migrate, app, worker, backup. Бот работает
  через webhook `/tg/webhook` внутри app (секрет `WEBHOOK_SECRET` в заголовке
  `X-Telegram-Bot-Api-Secret-Token`), отдельного процесса бота нет.
- Логи — JSON (`docker compose ... logs app`), ошибки дублируются в Telegram на
  `ALERT_CHAT_ID` не чаще раза в минуту.
- Бэкап — ежедневный `pg_dump` в `backups/`, хранится `BACKUP_KEEP_DAYS` дней
  (восстановление — в `deploy/backup.sh`).
- CI (GitHub Actions): ruff, black, pytest с PostgreSQL.

Первый запуск на сервере:

```bash
git clone https://github.com/k1ng-ali/tirazh.git ~/tirazh && cd ~/tirazh
cp .env.example .env   # DEV_MODE=false, BOT_TOKEN, BOT_USERNAME (без @), WEBHOOK_SECRET,
                       # PUBLIC_BASE_URL=https://tirazh.hashar.app, ALLOWED_TELEGRAM_IDS, ALERT_CHAT_ID
docker compose -f deploy/docker-compose.prod.yml --env-file .env up -d --build
```

В nginx Dovtalab (`/home/ali/Dovtalab/docker-compose.yml`, сервис nginx) смонтированы
`deploy/nginx/tirazh.conf` → `/etc/nginx/conf.d/tirazh.conf` и сертификаты Hashar →
`/etc/nginx/hashar-certs`. Вход — Telegram OpenID Connect: BotFather → @tirazh_ai →
Login Widget → Client ID/Secret в `.env` (`TELEGRAM_CLIENT_ID`, `TELEGRAM_CLIENT_SECRET`),
в Redirect URIs — `https://tirazh.hashar.app/oauth/telegram`.

Обновление: `./deploy/update.sh`. Коннектор в Claude: Settings → Connectors →
Add custom connector → `https://tirazh.hashar.app/mcp`.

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
├── main.py           # FastAPI: /healthz, доменные ошибки, /tg/webhook, /mcp и OAuth
├── api/
│   ├── oauth.py      # /oauth/login, /oauth/telegram, /oauth/dev-login
│   └── telegram_webhook.py # /tg/webhook: проверка секрета, апдейт → диспетчер бота
├── core/
│   ├── config.py     # Settings из .env
│   ├── logging.py    # JSON-логи в проде, ошибки — сообщением в Telegram (ALERT_CHAT_ID)
│   ├── database.py   # async engine, сессии, Base с единым именованием ограничений
│   └── errors.py     # доменные исключения (сервисы не бросают HTTPException)
├── enums/            # статусы поста, источники, роли, тарифы, итоги привязки/импорта
├── models/           # users, channels, channel_members, channel_profiles, posts, post_media, media_uploads, post_events, oauth_*
├── schemas/          # Pydantic: посты, каналы, стайлгайд, TelegramUserIn
├── repositories/     # запросы и upsert'ы: user, channel, channel_member, channel_profile, post, post_event, oauth
├── policy/
│   ├── channel_policy.py # «можно / нельзя»: канал свой, бот и автор могут публиковать (getChatMember)
│   ├── rights_cache.py   # кэш прав на 5 минут, сброс по my_chat_member
│   └── quota.py          # хук лимитов; сейчас — не больше N черновиков в час
├── services/
│   ├── post_service.py   # черновик → подтверждение по ревизии → очередь; правка опубликованного; списки
│   ├── publisher_service.py # публикация из очереди: забор, повторы, failed, зависшие в publishing
│   ├── preview_service.py # превью в личке: отправка, правка на месте, file_id медиа
│   ├── media_upload_service.py # фото и видео, присланные боту: «медиа #N», list_uploads
│   ├── oauth_service.py  # OAuth-провайдер для MCP SDK: клиенты, вход, коды, токены
│   ├── factory.py        # сборка PostService и PublisherService с превью (бот, воркер, позже MCP)
│   ├── post_state.py     # статусная машина поста
│   ├── channel_service.py # привязка канала, list_channels с текущим временем, стайлгайд
│   ├── channel_post_service.py # посты канала и импорт пересланных
│   └── user_service.py
├── telegram/
│   ├── gateway.py    # адаптер Bot API: права, уведомления, отправка и правка поста; постоянные/временные ошибки
│   ├── renderer.py   # вид поста: текст / фото / видео с подписью / текст с превью картинки / rich
│   ├── media_fetcher.py # скачивание фото и видео по URL с защитой от SSRF
│   ├── preview_keyboard.py # кнопки превью, callback data с ревизией
│   ├── links.py      # ссылка t.me на пост
│   ├── oidc.py       # вход через Telegram OpenID Connect: ссылка с PKCE, обмен кода, проверка id_token
│   ├── login_widget.py # проверка подписи Telegram Login Widget
│   ├── formatting.py # проверка и очистка HTML под Telegram, лимиты 4096/1024
│   ├── rich.py       # Rich Message: проверка Rich HTML и лимитов, медиа по tg://…?id=, ответ Telegram → HTML
│   └── texts.py      # тексты бота
├── bot/
│   ├── __main__.py   # python -m app.bot — long polling
│   ├── dispatcher.py # роутеры + middleware сессии БД
│   └── handlers/     # start, membership, channel_posts, preview (кнопки), dev (тест-команды), private
├── mcp_server/
│   ├── server.py     # MCPServer и 12 инструментов (описания для ИИ)
│   └── context.py    # сессия БД, адаптер Telegram, пользователь из токена, DomainError → ToolError
├── worker/
│   ├── __main__.py   # python -m app.worker — планировщик
│   └── scheduler.py  # цикл: забрать подошедшие, опубликовать, раз в минуту — восстановить зависшие
└── migrations/       # Alembic
tests/
├── unit/             # без БД
└── db/               # с живым PostgreSQL: временная БД на прогон, TRUNCATE между тестами
docs/SPEC.md          # спецификация MVP v1.1
```

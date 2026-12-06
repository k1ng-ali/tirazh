from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=".env")

    # Режим разработки: /docs, подробные ошибки, long polling вместо webhook
    DEV_MODE: bool = False
    LOG_LEVEL: str = "INFO"

    # ─── База данных ───────────────────────────────────────────────────────────
    DB_HOST: str
    DB_PORT: int = 5432
    DB_USER: str
    DB_PASSWORD: str
    DB_NAME: str

    # ─── Telegram ──────────────────────────────────────────────────────────────
    # Токен бота; пустой — бот не запускается (удобно для тестов и миграций)
    BOT_TOKEN: str = ""
    BOT_USERNAME: str = ""
    # Секрет заголовка X-Telegram-Bot-Api-Secret-Token для webhook
    WEBHOOK_SECRET: str = ""
    # Вход через Telegram (OpenID Connect): BotFather → бот → Login Widget.
    # Пусто — страница входа показывает старый виджет (нужен /setdomain)
    TELEGRAM_CLIENT_ID: str = ""
    TELEGRAM_CLIENT_SECRET: str = ""

    # Публичный https-адрес сервиса без слеша на конце (webhook, OAuth)
    PUBLIC_BASE_URL: str = ""

    # ─── Оповещения ────────────────────────────────────────────────────────────
    # Chat ID для ошибок (ERROR+) из логов; пусто — оповещения выключены
    ALERT_CHAT_ID: str = ""
    # Не чаще одного сообщения за столько секунд, остальное — пачкой
    ALERT_MIN_INTERVAL_SECONDS: int = 60

    # ─── Доступ ────────────────────────────────────────────────────────────────
    # Telegram ID через запятую, кому разрешён вход (allowlist MVP)
    ALLOWED_TELEGRAM_IDS: str = ""
    # Таймзона новых пользователей (IANA, например Asia/Dushanbe)
    DEFAULT_TIMEZONE: str = "UTC"
    # Только DEV_MODE: кнопка «Войти как dev-пользователь» на странице OAuth входит
    # под этим Telegram ID (виджет Telegram Login не работает на localhost)
    MCP_DEV_TELEGRAM_ID: int | None = None

    # ─── Лимиты ────────────────────────────────────────────────────────────────
    # Черновиков в час на пользователя — защита от зацикленного ИИ
    MAX_DRAFTS_PER_HOUR: int = 30
    # Сколько секунд помнить права из getChatMember (SPEC: кэш до 5 минут)
    RIGHTS_CACHE_TTL_SECONDS: int = 300

    @field_validator("DEFAULT_TIMEZONE")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @field_validator("ALLOWED_TELEGRAM_IDS")
    @classmethod
    def _check_allowed_ids(cls, value: str) -> str:
        for part in value.split(","):
            part = part.strip()
            if part and not part.lstrip("-").isdigit():
                raise ValueError(f"ALLOWED_TELEGRAM_IDS: not a number: {part!r}")
        return value

    @property
    def allowed_telegram_ids(self) -> frozenset[int]:
        return frozenset(int(part) for part in self.ALLOWED_TELEGRAM_IDS.split(",") if part.strip())

    @property
    def webhook_enabled(self) -> bool:
        """Прод: апдейты бота приходят на /tg/webhook, отдельный polling-процесс не нужен."""
        return bool(self.BOT_TOKEN and self.WEBHOOK_SECRET and self.PUBLIC_BASE_URL.startswith("https://"))

    @property
    def get_db_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )


settings = Settings()

from pydantic import BaseModel


class TelegramUserIn(BaseModel):
    """Пользователь Telegram из апдейта (from_user)."""

    telegram_user_id: int
    username: str | None = None
    first_name: str | None = None

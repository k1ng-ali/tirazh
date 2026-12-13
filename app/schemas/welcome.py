from typing import Annotated
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

BUTTON_URL_SCHEMES = {"http", "https", "tg"}
MAX_BUTTON_ROWS = 8
MAX_BUTTONS_IN_ROW = 4


class WelcomeButton(BaseModel):
    """Url-кнопка под приветствием."""

    text: str = Field(min_length=1, max_length=64, description="Button label.")
    url: str = Field(description="https://, http:// or tg:// link the button opens.")

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Button text is empty")
        return value

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        value = value.strip()
        if urlparse(value).scheme not in BUTTON_URL_SCHEMES:
            raise ValueError("Button url must start with https://, http:// or tg://")
        return value


# Ряд url-кнопок под приветствием
ButtonRow = Annotated[list[WelcomeButton], Field(min_length=1, max_length=MAX_BUTTONS_IN_ROW)]


class WelcomeIn(BaseModel):
    """Частичное обновление приветствия: меняется только переданное."""

    text: str | None = None
    buttons: list[ButtonRow] | None = Field(default=None, max_length=MAX_BUTTON_ROWS)
    enabled: bool | None = None


class WelcomeOut(BaseModel):
    channel_id: int
    configured: bool
    text: str | None = None
    buttons: list[list[WelcomeButton]] = Field(default_factory=list)
    enabled: bool = False
    # Сколько приветствий Telegram принял
    sent_count: int = 0
    # Последняя ошибка отправки (null — последняя отправка прошла)
    last_error: str | None = None
    # Есть ли у бота право «приветственные сообщения» (null — не удалось проверить)
    bot_can_send_welcome: bool | None = None


class WelcomeWithWarningsOut(BaseModel):
    welcome: WelcomeOut
    warnings: list[str] = Field(default_factory=list)

"""
Проверка данных Telegram Login Widget (https://core.telegram.org/widgets/login).

Виджет возвращает поля пользователя и hash = HMAC-SHA256(data_check_string,
key = SHA256(bot_token)). data_check_string — поля (кроме hash) в виде key=value,
отсортированные по ключу и соединённые \\n. auth_date не старше суток — защита
от повторного использования старой ссылки.
"""

import hashlib
import hmac
import time

from app.core.errors import InvalidInputError
from app.schemas.telegram import TelegramUserIn

# Поля, которые присылает виджет; остальные параметры запроса (наш request) в подпись не входят
WIDGET_FIELDS = {"id", "first_name", "last_name", "username", "photo_url", "auth_date"}
MAX_AGE_SECONDS = 24 * 60 * 60


def _expected_hash(fields: dict[str, str], bot_token: str) -> str:
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hashlib.sha256(bot_token.encode()).digest()
    return hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()


def verify_login(data: dict[str, str], bot_token: str, now: float | None = None) -> TelegramUserIn:
    received = data.get("hash", "")
    fields = {key: value for key, value in data.items() if key in WIDGET_FIELDS}
    if not received or "id" not in fields or "auth_date" not in fields:
        raise InvalidInputError("Telegram login data is incomplete")
    if not hmac.compare_digest(_expected_hash(fields, bot_token), received):
        raise InvalidInputError("Telegram login signature is invalid")
    try:
        auth_date = int(fields["auth_date"])
        telegram_user_id = int(fields["id"])
    except ValueError:
        raise InvalidInputError("Telegram login data is malformed") from None
    if (now or time.time()) - auth_date > MAX_AGE_SECONDS:
        raise InvalidInputError("Telegram login is too old, sign in again")
    return TelegramUserIn(
        telegram_user_id=telegram_user_id,
        username=fields.get("username"),
        first_name=fields.get("first_name"),
    )

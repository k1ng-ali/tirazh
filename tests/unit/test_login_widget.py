import hashlib
import hmac
import time

import pytest

from app.core.errors import InvalidInputError
from app.telegram.login_widget import verify_login

BOT_TOKEN = "123456:TEST-token"


def signed(fields: dict[str, str], token: str = BOT_TOKEN) -> dict[str, str]:
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hashlib.sha256(token.encode()).digest()
    return {**fields, "hash": hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()}


def fresh_fields(**extra) -> dict[str, str]:
    return {"id": "1001", "first_name": "Ali", "username": "ali", "auth_date": str(int(time.time())), **extra}


def test_verify_login_valid():
    user = verify_login(signed(fresh_fields()), BOT_TOKEN)
    assert user.telegram_user_id == 1001
    assert user.username == "ali" and user.first_name == "Ali"


def test_verify_login_ignores_foreign_params_outside_signature():
    data = signed(fresh_fields())
    data["request"] = "our-own-param"
    assert verify_login(data, BOT_TOKEN).telegram_user_id == 1001


def test_verify_login_rejects_tampered_id():
    data = signed(fresh_fields())
    data["id"] = "2002"
    with pytest.raises(InvalidInputError):
        verify_login(data, BOT_TOKEN)


def test_verify_login_rejects_other_bot_token():
    with pytest.raises(InvalidInputError):
        verify_login(signed(fresh_fields(), token="999:other"), BOT_TOKEN)


def test_verify_login_rejects_old_auth_date():
    old = fresh_fields(auth_date=str(int(time.time()) - 2 * 24 * 3600))
    with pytest.raises(InvalidInputError, match="too old"):
        verify_login(signed(old), BOT_TOKEN)


def test_verify_login_rejects_missing_hash():
    with pytest.raises(InvalidInputError):
        verify_login(fresh_fields(), BOT_TOKEN)

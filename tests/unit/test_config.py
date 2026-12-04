import pytest
from pydantic import ValidationError

from app.core.config import Settings

BASE = {
    "DB_HOST": "db",
    "DB_USER": "u",
    "DB_PASSWORD": "p",
    "DB_NAME": "n",
}


def make_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **{**BASE, **overrides})


def test_db_url_built_from_parts():
    settings = make_settings(DB_PORT=5433)
    assert settings.get_db_url == "postgresql+asyncpg://u:p@db:5433/n"


def test_allowed_ids_empty_by_default():
    assert make_settings().allowed_telegram_ids == frozenset()


def test_allowed_ids_parsed_with_spaces():
    settings = make_settings(ALLOWED_TELEGRAM_IDS=" 123, 456 ,,")
    assert settings.allowed_telegram_ids == frozenset({123, 456})


def test_allowed_ids_reject_garbage():
    with pytest.raises(ValidationError):
        make_settings(ALLOWED_TELEGRAM_IDS="123,abc")


def test_timezone_valid():
    assert make_settings(DEFAULT_TIMEZONE="Asia/Dushanbe").DEFAULT_TIMEZONE == "Asia/Dushanbe"


def test_timezone_invalid():
    with pytest.raises(ValidationError):
        make_settings(DEFAULT_TIMEZONE="Mars/Olympus")

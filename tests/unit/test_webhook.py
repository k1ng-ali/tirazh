import json
import logging
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import telegram_webhook
from app.core.config import settings
from app.core.logging import JsonFormatter

SECRET = "s3cr3t-webhook"
UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "date": 0,
        "chat": {"id": 1001, "type": "private"},
        "from": {"id": 1001, "is_bot": False, "first_name": "Ali"},
        "text": "/start",
    },
}


class FakeDispatcher:
    def __init__(self, fail: bool = False):
        self.updates = []
        self.fail = fail

    async def feed_update(self, bot, update):
        self.updates.append(update)
        if self.fail:
            raise RuntimeError("handler crashed")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_SECRET", SECRET)
    app = FastAPI()
    app.include_router(telegram_webhook.router)
    yield TestClient(app)
    telegram_webhook.state.bot = telegram_webhook.state.dp = None


def run_with(dp: FakeDispatcher) -> None:
    telegram_webhook.state.bot = object()
    telegram_webhook.state.dp = dp


def post(client: TestClient, secret: str | None):
    headers = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret is not None else {}
    return client.post("/tg/webhook", json=UPDATE, headers=headers)


def test_webhook_rejects_missing_secret(client):
    run_with(FakeDispatcher())
    assert post(client, None).status_code == 403


def test_webhook_rejects_wrong_secret(client):
    dp = FakeDispatcher()
    run_with(dp)
    assert post(client, "wrong").status_code == 403
    assert dp.updates == []


def test_webhook_rejects_when_secret_not_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_SECRET", "")
    run_with(FakeDispatcher())
    assert post(client, "").status_code == 403


def test_webhook_feeds_update(client):
    dp = FakeDispatcher()
    run_with(dp)
    assert post(client, SECRET).status_code == 200
    assert dp.updates[0].update_id == 1
    assert dp.updates[0].message.text == "/start"


def test_webhook_handler_error_still_200(client):
    run_with(FakeDispatcher(fail=True))
    # Иначе Telegram повторял бы апдейт бесконечно
    assert post(client, SECRET).status_code == 200


def test_webhook_503_when_bot_not_running(client):
    assert post(client, SECRET).status_code == 503


def test_webhook_enabled_needs_https_and_secret(monkeypatch):
    monkeypatch.setattr(settings, "BOT_TOKEN", "1:x")
    monkeypatch.setattr(settings, "WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://127.0.0.1:8030")
    assert not settings.webhook_enabled
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://tirazh.example.com")
    assert settings.webhook_enabled
    monkeypatch.setattr(settings, "WEBHOOK_SECRET", "")
    assert not settings.webhook_enabled


def test_json_formatter_includes_extra_and_exception():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.getLogger("t").makeRecord(
            "t", logging.ERROR, __file__, 1, "post %s failed", (7,), sys.exc_info(), extra={"post_id": 7}
        )
    line = json.loads(JsonFormatter().format(record))
    assert line["level"] == "ERROR" and line["msg"] == "post 7 failed"
    assert line["post_id"] == 7
    assert "ValueError: boom" in line["exc"]

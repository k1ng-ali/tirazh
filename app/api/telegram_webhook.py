"""
Webhook бота: POST /tg/webhook (прод).

Telegram присылает апдейт и заголовок X-Telegram-Bot-Api-Secret-Token — тот же
секрет, что передан в setWebhook (WEBHOOK_SECRET). Без верного секрета — 403:
подделать апдейт от имени пользователя нельзя.

Диспетчер тот же, что у long polling (app.bot.dispatcher). Ошибка в хендлере
не превращается в 500: иначе Telegram повторял бы апдейт снова и снова.
"""

import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request, Response, status

from app.core.config import settings

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/tg/webhook"

router = APIRouter(tags=["Telegram • Webhook"])


class _WebhookState:
    bot: Bot | None = None
    dp: Dispatcher | None = None


state = _WebhookState()


def webhook_url() -> str:
    return settings.PUBLIC_BASE_URL.rstrip("/") + WEBHOOK_PATH


def secret_is_valid(received: str | None) -> bool:
    expected = settings.WEBHOOK_SECRET
    return bool(expected and received) and hmac.compare_digest(received.encode(), expected.encode())


@asynccontextmanager
async def webhook_lifespan() -> AsyncIterator[None]:
    """Бот и диспетчер на время работы API; setWebhook при старте."""
    from app.bot.dispatcher import build_dispatcher
    from app.telegram.gateway import TelegramGateway

    bot = Bot(settings.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher(tg=TelegramGateway(bot))
    state.bot, state.dp = bot, dp
    try:
        await bot.set_webhook(
            webhook_url(),
            secret_token=settings.WEBHOOK_SECRET,
            allowed_updates=dp.resolve_used_update_types(),
            drop_pending_updates=False,
        )
        logger.info("Webhook set: %s", webhook_url())
    except Exception:
        # Telegram недоступен при старте — API всё равно поднимаем, webhook
        # останется прежним (тот же адрес) и апдейты продолжат приходить
        logger.exception("setWebhook failed")
    try:
        yield
    finally:
        state.bot, state.dp = None, None
        await bot.session.close()


@router.post(WEBHOOK_PATH, include_in_schema=False)
async def telegram_webhook(request: Request) -> Response:
    if not secret_is_valid(request.headers.get("X-Telegram-Bot-Api-Secret-Token")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid secret token")
    if state.bot is None or state.dp is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Bot is not running")

    data = await request.json()
    try:
        update = Update.model_validate(data, context={"bot": state.bot})
        await state.dp.feed_update(state.bot, update)
    except Exception:
        logger.exception("Update handling failed", extra={"update_id": data.get("update_id")})
    return Response(status_code=status.HTTP_200_OK)

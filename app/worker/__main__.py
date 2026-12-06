"""
Воркер планировщика: python -m app.worker

Публикует посты из очереди в каналы. Можно запускать несколько экземпляров:
посты забираются атомарно (FOR UPDATE SKIP LOCKED), дублей не будет.
С ботом на long polling не конфликтует — воркер апдейты не получает.
"""

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.telegram.gateway import TelegramGateway
from app.worker.scheduler import run_forever


async def main() -> None:
    logging.basicConfig(
        level=settings.LOG_LEVEL,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set")

    logger = logging.getLogger(__name__)
    bot = Bot(settings.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        try:
            me = await bot.me()
            logger.info("Scheduler worker started as @%s", me.username)
        except TelegramAPIError as exc:
            # Сеть до Telegram недоступна — не падаем: публикации сами повторят попытку
            logger.warning("Scheduler worker started, getMe failed: %s", exc)
        await run_forever(AsyncSessionLocal, TelegramGateway(bot))
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())

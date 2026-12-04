"""
Бот на long polling (локальная разработка): python -m app.bot

В проде апдейты придут через webhook в FastAPI (шаг 8), диспетчер тот же.
Одновременно может работать только один polling-процесс на токен.
"""

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.bot.dispatcher import build_dispatcher
from app.core.config import settings
from app.telegram.gateway import TelegramGateway


async def main() -> None:
    logging.basicConfig(
        level=settings.LOG_LEVEL,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set")

    bot = Bot(settings.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher(tg=TelegramGateway(bot))

    me = await bot.me()
    logging.getLogger(__name__).info("Bot @%s started (long polling)", me.username)

    # Если раньше стоял webhook, polling не получит апдейты
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())

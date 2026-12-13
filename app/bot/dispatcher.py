from aiogram import Dispatcher

from app.bot.handlers import channel_posts, dev, membership, preview, private, start, subscribers
from app.bot.middlewares import DbSessionMiddleware
from app.core.config import settings
from app.telegram.gateway import TelegramGateway


def build_dispatcher(tg: TelegramGateway) -> Dispatcher:
    """
    Один диспетчер для long polling (локально) и webhook (прод, шаг 8).
    tg доступен в хендлерах как аргумент tg, сессия БД — как db.
    """
    dp = Dispatcher()
    dp["tg"] = tg
    dp.update.outer_middleware(DbSessionMiddleware())
    # Порядок важен: private с общим хендлером «всё остальное» — последним
    dp.include_routers(
        start.router, membership.router, subscribers.router, channel_posts.router, preview.router
    )
    if settings.DEV_MODE:
        dp.include_router(dev.router)
    dp.include_router(private.router)
    return dp

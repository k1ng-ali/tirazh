from aiogram import Dispatcher

from app.bot.handlers import channel_posts, membership, private, start
from app.bot.middlewares import DbSessionMiddleware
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
    dp.include_routers(start.router, membership.router, channel_posts.router, private.router)
    return dp

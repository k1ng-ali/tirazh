"""
Цикл планировщика: забрать подошедшие посты, опубликовать, раз в минуту
восстановить зависшие в publishing.

Каждый пост публикуется в своей сессии БД: сбой одного не мешает остальным.
Пост, на котором воркер упал, остаётся в publishing — его подберёт recover_stuck.
"""

import asyncio
import logging
import time

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.factory import build_publisher_service
from app.telegram.gateway import TelegramGateway

logger = logging.getLogger(__name__)

# «Опубликовать сейчас» должно уходить в канал за пару секунд
POLL_INTERVAL_SECONDS = 2.0
RECOVERY_INTERVAL_SECONDS = 60.0


async def recover_stuck(session_factory: async_sessionmaker[AsyncSession], tg: TelegramGateway) -> list[int]:
    async with session_factory() as db:
        return await build_publisher_service(db, tg).recover_stuck()


async def run_once(session_factory: async_sessionmaker[AsyncSession], tg: TelegramGateway) -> list[int]:
    """Один проход очереди. Возвращает id забранных постов."""
    async with session_factory() as db:
        post_ids = await build_publisher_service(db, tg).claim_due()

    for post_id in post_ids:
        try:
            async with session_factory() as db:
                await build_publisher_service(db, tg).publish(post_id)
        except Exception:
            # Пост останется в publishing и через STUCK_AFTER станет failed
            logger.exception("Publishing post %s crashed", post_id)
    return post_ids


async def run_forever(session_factory: async_sessionmaker[AsyncSession], tg: TelegramGateway) -> None:
    last_recovery = float("-inf")
    while True:
        claimed: list[int] = []
        try:
            if time.monotonic() - last_recovery >= RECOVERY_INTERVAL_SECONDS:
                await recover_stuck(session_factory, tg)
                last_recovery = time.monotonic()
            claimed = await run_once(session_factory, tg)
        except Exception:
            logger.exception("Scheduler tick failed")
        # Забрали полную пачку — сразу следующий проход, иначе пауза
        if not claimed:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

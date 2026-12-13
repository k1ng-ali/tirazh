"""
Подписчики каналов: приветствие сразу после подписки (SPEC 1.4).

chat_member приходит только ботам-администраторам и только если он есть в
allowed_updates — диспетчер добавляет его сам, раз есть этот хендлер.
"""

import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import JOIN_TRANSITION, ChatMemberUpdatedFilter
from aiogram.types import ChatMemberUpdated
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.welcome import WelcomeOutcomeEnum
from app.services.welcome_service import Recipient, WelcomeService
from app.telegram.gateway import TelegramGateway

logger = logging.getLogger(__name__)

router = Router(name="subscribers")


@router.chat_member(F.chat.type == ChatType.CHANNEL, ChatMemberUpdatedFilter(JOIN_TRANSITION))
async def on_subscribed(event: ChatMemberUpdated, db: AsyncSession, tg: TelegramGateway):
    member = event.new_chat_member.user
    if member.is_bot:
        return
    outcome = await WelcomeService(db=db, tg=tg).on_subscribed(
        telegram_chat_id=event.chat.id,
        telegram_user_id=member.id,
        recipient=Recipient(first_name=member.first_name, last_name=member.last_name),
    )
    if outcome != WelcomeOutcomeEnum.skipped:
        logger.info("welcome chat=%s outcome=%s", event.chat.id, outcome.value)

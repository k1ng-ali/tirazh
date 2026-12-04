import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import ChatMemberUpdated
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.telegram import TelegramUserIn
from app.services.channel_service import ChannelService
from app.telegram.gateway import MemberRights, TelegramGateway

logger = logging.getLogger(__name__)

router = Router(name="membership")


@router.my_chat_member(F.chat.type == ChatType.CHANNEL)
async def on_bot_membership(event: ChatMemberUpdated, db: AsyncSession, tg: TelegramGateway):
    outcome = await ChannelService(db=db, tg=tg).handle_bot_membership(
        telegram_chat_id=event.chat.id,
        title=event.chat.title or "",
        username=event.chat.username,
        bot_rights=MemberRights.from_member(event.new_chat_member),
        actor=TelegramUserIn(
            telegram_user_id=event.from_user.id,
            username=event.from_user.username,
            first_name=event.from_user.first_name,
        ),
    )
    logger.info(
        "my_chat_member chat=%s actor=%s outcome=%s", event.chat.id, event.from_user.id, outcome.value
    )

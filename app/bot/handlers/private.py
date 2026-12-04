from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import Message, MessageOriginChannel
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.channel_posts import message_html
from app.services.channel_post_service import ChannelPostService
from app.telegram import texts

router = Router(name="private")
router.message.filter(F.chat.type == ChatType.PRIVATE)


@router.message(F.forward_origin.type == "channel")
async def on_forwarded_post(message: Message, db: AsyncSession):
    """Автор пересылает старый пост своего канала — сохраняем как пример стиля."""
    origin: MessageOriginChannel = message.forward_origin
    outcome = await ChannelPostService(db=db).import_forwarded_post(
        actor_telegram_id=message.from_user.id,
        telegram_chat_id=origin.chat.id,
        telegram_message_id=origin.message_id,
        text=message_html(message),
        published_at=origin.date,
    )
    reply = texts.import_result(outcome, origin.chat.title)
    if reply:
        await message.answer(reply)


@router.message()
async def on_other_message(message: Message):
    await message.answer(texts.HELP)

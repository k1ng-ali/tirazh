from aiogram import Router
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.channel_post_service import ChannelPostService

router = Router(name="channel_posts")


def message_html(message: Message) -> str:
    """Текст или подпись в HTML; пусто, если в сообщении нет текста."""
    if not (message.text or message.caption):
        return ""
    return message.html_text


@router.channel_post()
@router.edited_channel_post()
async def on_channel_post(message: Message, db: AsyncSession):
    await ChannelPostService(db=db).save_channel_post(
        telegram_chat_id=message.chat.id,
        chat_title=message.chat.title or "",
        chat_username=message.chat.username,
        telegram_message_id=message.message_id,
        text=message_html(message),
        published_at=message.date,
    )

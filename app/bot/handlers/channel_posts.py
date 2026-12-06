from aiogram import Router
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.post_format import PostFormatEnum
from app.services.channel_post_service import ChannelPostService
from app.telegram.rich import rich_to_html

router = Router(name="channel_posts")


def message_html(message: Message) -> str:
    """Текст или подпись в HTML (rich-сообщение — в Rich HTML); пусто, если текста нет."""
    if message.rich_message is not None:
        return rich_to_html(message.rich_message)
    if not (message.text or message.caption):
        return ""
    return message.html_text


def message_format(message: Message) -> str:
    return PostFormatEnum.rich.value if message.rich_message is not None else PostFormatEnum.text.value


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
        post_format=message_format(message),
    )

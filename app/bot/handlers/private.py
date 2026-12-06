from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import Message, MessageOriginChannel
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.channel_posts import message_format, message_html
from app.enums.media import MediaKindEnum
from app.services.channel_post_service import ChannelPostService
from app.services.media_upload_service import MediaUploadService, TelegramFileIn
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
        post_format=message_format(message),
    )
    reply = texts.import_result(outcome, origin.chat.title)
    if reply:
        await message.answer(reply)


def telegram_file(message: Message) -> TelegramFileIn | None:
    """Фото (самый большой размер) или видео из сообщения."""
    if message.video is not None:
        video = message.video
        return TelegramFileIn(
            kind=MediaKindEnum.video,
            file_id=video.file_id,
            file_unique_id=video.file_unique_id,
            width=video.width,
            height=video.height,
            duration=video.duration,
            file_size=video.file_size,
            mime_type=video.mime_type,
        )
    if message.photo:
        photo = message.photo[-1]
        return TelegramFileIn(
            kind=MediaKindEnum.photo,
            file_id=photo.file_id,
            file_unique_id=photo.file_unique_id,
            width=photo.width,
            height=photo.height,
            file_size=photo.file_size,
        )
    return None


@router.message(F.video | F.photo)
async def on_media_upload(message: Message, db: AsyncSession):
    """Фото или видео для поста: сохраняем file_id, отвечаем номером медиа."""
    file = telegram_file(message)
    outcome, upload = await MediaUploadService(db=db).save_from_telegram(message.from_user.id, file)
    await message.reply(texts.upload_result(outcome, file.kind, upload.id if upload else None))


@router.message(F.document.mime_type.startswith("video/"))
async def on_video_as_file(message: Message):
    await message.reply(texts.UPLOAD_VIDEO_AS_FILE)


@router.message()
async def on_other_message(message: Message):
    await message.answer(texts.HELP)

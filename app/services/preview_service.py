"""
Превью поста в личке автора (SPEC: «Превью черновика»).

- Отрисовка та же, что и при публикации (app.telegram.renderer).
- Одно превью на пост: правится на месте; сменился тип сообщения — старое
  удаляется, присылается новое.
- Медиа по URL скачивается сервисом и загружается в Telegram один раз, дальше
  используется file_id (загрузки автора — сразу по file_id).
- Не доставили превью (автор не нажимал /start) — пост не теряется, ИИ получает
  предупреждение.
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidInputError
from app.enums.post_format import PostFormatEnum
from app.models.channel import Channel
from app.models.post import Post
from app.repositories.user_repo import UserRepository
from app.telegram.gateway import (
    DeliveryError,
    RejectedError,
    ReplaceNeededError,
    SentMessage,
    TelegramGateway,
)
from app.telegram.links import post_link
from app.telegram.media_fetcher import MediaFetcher
from app.telegram.preview_keyboard import preview_keyboard
from app.telegram.renderer import render_post

logger = logging.getLogger(__name__)


class PreviewService:
    def __init__(self, db: AsyncSession, tg: TelegramGateway, fetcher: MediaFetcher | None = None):
        self.db = db
        self.tg = tg
        self.fetcher = fetcher or MediaFetcher()
        self.user_repo = UserRepository(db=db)

    async def fetch_media(self, kind: str, url: str) -> bytes:
        """InvalidInputError, если файл не скачать — вызывается до сохранения черновика."""
        return await self.fetcher.fetch(kind, url)

    async def show(
        self,
        post: Post,
        channel: Channel,
        media_bytes: bytes | None = None,
        media_changed: bool = False,
    ) -> list[str]:
        """
        Отправить или обновить превью. Возвращает предупреждения для ИИ.

        media_changed — медиа поста заменили: превью меняет файл (editMessageMedia),
        иначе правится только подпись и кнопки.
        """
        author = await self.user_repo.get(post.author_user_id) if post.author_user_id else None
        if author is None:
            return []

        rendered = render_post(post.text, post.media, post.format)
        media = post.media[0] if post.media else None
        markup = preview_keyboard(
            post, channel, author.timezone, link=post_link(channel, post.telegram_message_id)
        )

        if not rendered.has_media_file or rendered.file_id:
            media_bytes = None
        elif media_bytes is None:
            try:
                media_bytes = await self.fetch_media(media.kind, media.url)
            except InvalidInputError as exc:
                return [f"Preview not sent: {exc.message}"]

        chat_id = author.telegram_user_id
        try:
            if post.preview_message_id is not None:
                try:
                    sent = await self.tg.edit_rendered(
                        chat_id,
                        post.preview_message_id,
                        rendered,
                        markup,
                        media_bytes,
                        keep_media=not media_changed and media_bytes is None,
                    )
                except ReplaceNeededError:
                    await self.tg.discard_message(chat_id, post.preview_message_id)
                    sent = await self.tg.send_rendered(chat_id, rendered, markup, media_bytes)
            else:
                sent = await self.tg.send_rendered(chat_id, rendered, markup, media_bytes)
        except RejectedError as exc:
            logger.info("Preview for post %s rejected by Telegram: %s", post.id, exc)
            return [f"Telegram rejected the preview: {exc}. Fix the post with update_draft."]
        except DeliveryError as exc:
            logger.info("Preview for post %s not delivered: %s", post.id, exc)
            return [
                "Preview was not delivered to the author in Telegram. Ask them to open the bot "
                "and press /start, then call update_draft or publish_draft again."
            ]

        post.preview_message_id = sent.message_id
        remember_file_ids(post, sent)
        await self.db.commit()
        return []


def remember_file_ids(post: Post, sent: SentMessage) -> None:
    """
    file_id медиа из ответа Telegram: дальше файл не скачивается и не загружается
    заново. У сообщения с превью ссылки file_id нет — там и запоминать нечего.
    """
    if post.format == PostFormatEnum.rich.value:
        # Порядок медиа в ответе — порядок в HTML; не сошлось число — не угадываем
        if len(sent.media_file_ids) == len(post.media):
            for item, file_id in zip(post.media, sent.media_file_ids, strict=True):
                item.file_id = item.file_id or file_id
        return
    if sent.file_id and post.media and not post.media[0].file_id:
        post.media[0].file_id = sent.file_id

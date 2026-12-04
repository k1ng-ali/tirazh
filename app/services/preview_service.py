"""
Превью поста в личке автора (SPEC: «Превью черновика»).

- Отрисовка та же, что и при публикации (app.telegram.renderer).
- Одно превью на пост: правится на месте; сменился тип сообщения — старое
  удаляется, присылается новое.
- Картинка скачивается сервисом и загружается в Telegram один раз, дальше
  используется file_id.
- Не доставили превью (автор не нажимал /start) — пост не теряется, ИИ получает
  предупреждение.
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidInputError
from app.models.channel import Channel
from app.models.post import Post
from app.repositories.user_repo import UserRepository
from app.telegram.gateway import DeliveryError, ReplaceNeededError, TelegramGateway
from app.telegram.images import ImageFetcher
from app.telegram.links import post_link
from app.telegram.preview_keyboard import preview_keyboard
from app.telegram.renderer import RenderModeEnum, render_post

logger = logging.getLogger(__name__)


class PreviewService:
    def __init__(self, db: AsyncSession, tg: TelegramGateway, images: ImageFetcher | None = None):
        self.db = db
        self.tg = tg
        self.images = images or ImageFetcher()
        self.user_repo = UserRepository(db=db)

    async def fetch_image(self, url: str) -> bytes:
        """InvalidInputError, если картинку не скачать — вызывается до сохранения черновика."""
        return await self.images.fetch(url)

    async def show(self, post: Post, channel: Channel, image_bytes: bytes | None = None) -> list[str]:
        """Отправить или обновить превью. Возвращает предупреждения для ИИ."""
        author = await self.user_repo.get(post.author_user_id) if post.author_user_id else None
        if author is None:
            return []

        rendered = render_post(post.text, post.image_url, post.image_file_id)
        markup = preview_keyboard(
            post, channel, author.timezone, link=post_link(channel, post.telegram_message_id)
        )

        photo_bytes = None
        if rendered.mode == RenderModeEnum.photo and not post.image_file_id:
            try:
                photo_bytes = image_bytes or await self.fetch_image(post.image_url)
            except InvalidInputError as exc:
                return [f"Preview not sent: {exc.message}"]

        chat_id = author.telegram_user_id
        try:
            if post.preview_message_id is not None:
                try:
                    sent = await self.tg.edit_rendered(
                        chat_id, post.preview_message_id, rendered, markup, photo_bytes
                    )
                except ReplaceNeededError:
                    await self.tg.discard_message(chat_id, post.preview_message_id)
                    sent = await self.tg.send_rendered(chat_id, rendered, markup, photo_bytes)
            else:
                sent = await self.tg.send_rendered(chat_id, rendered, markup, photo_bytes)
        except DeliveryError as exc:
            logger.info("Preview for post %s not delivered: %s", post.id, exc)
            return [
                "Preview was not delivered to the author in Telegram. Ask them to open the bot "
                "and press /start, then call update_draft or publish_draft again."
            ]

        post.preview_message_id = sent.message_id
        if sent.photo_file_id:
            post.image_file_id = sent.photo_file_id
        await self.db.commit()
        return []

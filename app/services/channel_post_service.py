"""
Сохранение постов канала для контекста ИИ (get_recent_posts):

- channel_post / edited_channel_post — всё, что выходит в привязанном канале;
- пересланные автором старые посты — Bot API не отдаёт историю до добавления бота.

Текст хранится в HTML (Message.html_text), чтобы ИИ видел форматирование;
rich-сообщения — в Rich HTML с format=rich (SPEC 1.3).
"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.channel import ImportOutcomeEnum
from app.enums.post_format import PostFormatEnum
from app.repositories.channel_member_repo import ChannelMemberRepository
from app.repositories.channel_repo import ChannelRepository
from app.repositories.post_repo import PostRepository
from app.repositories.user_repo import UserRepository
from app.services.user_service import is_telegram_id_allowed


class ChannelPostService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = PostRepository(db=db)
        self.channel_repo = ChannelRepository(db=db)
        self.member_repo = ChannelMemberRepository(db=db)
        self.user_repo = UserRepository(db=db)

    async def save_channel_post(
        self,
        telegram_chat_id: int,
        chat_title: str,
        chat_username: str | None,
        telegram_message_id: int,
        text: str,
        published_at: datetime,
        post_format: str = PostFormatEnum.text.value,
    ) -> bool:
        """False — канал не привязан или пост без текста (сохранять нечего)."""
        if not text.strip():
            return False
        channel = await self.channel_repo.get_by_telegram_id(telegram_chat_id)
        if channel is None:
            return False

        if channel.title != chat_title or channel.username != chat_username:
            await self.channel_repo.update_info(
                channel_id=channel.id, title=chat_title, username=chat_username
            )
        await self.repo.upsert_channel_post(
            channel_id=channel.id,
            telegram_message_id=telegram_message_id,
            text=text,
            published_at=published_at,
            post_format=post_format,
        )
        await self.db.commit()
        return True

    async def import_forwarded_post(
        self,
        actor_telegram_id: int,
        telegram_chat_id: int,
        telegram_message_id: int,
        text: str,
        published_at: datetime,
        post_format: str = PostFormatEnum.text.value,
    ) -> ImportOutcomeEnum:
        if not is_telegram_id_allowed(actor_telegram_id):
            return ImportOutcomeEnum.not_allowed
        if not text.strip():
            return ImportOutcomeEnum.empty

        channel = await self.channel_repo.get_by_telegram_id(telegram_chat_id)
        if channel is None:
            return ImportOutcomeEnum.not_linked

        # Импортировать можно только в свой канал
        user = await self.user_repo.get_by_telegram_id(actor_telegram_id)
        if user is None or await self.member_repo.get_active(user_id=user.id, channel_id=channel.id) is None:
            return ImportOutcomeEnum.not_member

        inserted = await self.repo.insert_imported_post(
            channel_id=channel.id,
            author_user_id=user.id,
            telegram_message_id=telegram_message_id,
            text=text,
            published_at=published_at,
            post_format=post_format,
        )
        await self.db.commit()
        return ImportOutcomeEnum.saved if inserted else ImportOutcomeEnum.duplicate

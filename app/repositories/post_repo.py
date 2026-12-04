from datetime import datetime

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert

from app.enums.post_source import PostSourceEnum
from app.enums.post_status import PostStatusEnum
from app.models.post import Post
from app.repositories.base_repo import BaseRepository

_UQ_CHANNEL_MESSAGE = "uq_posts_channel_id_telegram_message_id"


class PostRepository(BaseRepository):

    async def upsert_channel_post(
        self,
        channel_id: int,
        telegram_message_id: int,
        text: str,
        published_at: datetime,
    ) -> None:
        """
        Пост из channel_post / edited_channel_post.

        Новый — сохраняется как source=channel. Уже известный (в том числе
        опубликованный сервисом и потом исправленный руками в Telegram) —
        обновляется только текст; источник и статус не трогаем.
        """
        stmt = (
            insert(Post)
            .values(
                channel_id=channel_id,
                telegram_message_id=telegram_message_id,
                text=text,
                source=PostSourceEnum.channel.value,
                status=PostStatusEnum.published.value,
                published_at=published_at,
            )
            .on_conflict_do_update(
                constraint=_UQ_CHANNEL_MESSAGE,
                set_={"text": text, "updated_at": func.now()},
            )
        )
        await self.db.execute(stmt)

    async def insert_imported_post(
        self,
        channel_id: int,
        author_user_id: int,
        telegram_message_id: int,
        text: str,
        published_at: datetime,
    ) -> bool:
        """Пересланный боту пост. False — такой пост уже есть."""
        stmt = (
            insert(Post)
            .values(
                channel_id=channel_id,
                author_user_id=author_user_id,
                telegram_message_id=telegram_message_id,
                text=text,
                source=PostSourceEnum.import_.value,
                status=PostStatusEnum.published.value,
                published_at=published_at,
            )
            .on_conflict_do_nothing(constraint=_UQ_CHANNEL_MESSAGE)
            .returning(Post.id)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none() is not None

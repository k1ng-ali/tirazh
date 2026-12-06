from datetime import datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.enums.post_format import PostFormatEnum
from app.enums.post_source import PostSourceEnum
from app.enums.post_status import PostStatusEnum
from app.models.channel import Channel
from app.models.channel_member import ChannelMember
from app.models.media import PostMedia
from app.models.post import Post
from app.repositories.base_repo import BaseRepository

_UQ_CHANNEL_MESSAGE = "uq_posts_channel_id_telegram_message_id"


class PostRepository(BaseRepository):

    # ─── Посты сервиса ────────────────────────────────────────────────────────

    async def get(self, post_id: int, for_update: bool = False) -> Post | None:
        stmt = select(Post).where(Post.id == post_id)
        if for_update:
            # Переходы статуса — под блокировкой строки (кнопка и ИИ одновременно)
            stmt = stmt.with_for_update()
        result = await self.db.execute(stmt.execution_options(populate_existing=True))
        return result.scalar_one_or_none()

    async def create(
        self,
        channel_id: int,
        author_user_id: int,
        text: str,
        media: list[PostMedia],
        publish_at: datetime | None,
        post_format: str = PostFormatEnum.text.value,
    ) -> Post:
        post = Post(
            channel_id=channel_id,
            author_user_id=author_user_id,
            text=text,
            format=post_format,
            media=media,
            publish_at=publish_at,
            source=PostSourceEnum.service.value,
            status=PostStatusEnum.draft.value,
            revision=1,
        )
        self.db.add(post)
        await self.db.flush()
        await self.db.refresh(post)
        return post

    async def replace_media(self, post: Post, media: list[PostMedia]) -> None:
        """
        Заменить медиа поста. Старые строки удаляются отдельным flush: иначе
        INSERT новых идёт раньше DELETE и нарушает uq (post_id, position).
        """
        post.media.clear()
        await self.db.flush()
        post.media.extend(media)
        await self.db.flush()

    async def list_for_member(
        self,
        user_id: int,
        channel_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[tuple[Post, Channel]]:
        """Посты сервиса в каналах, привязанных к пользователю, — новые сверху."""
        stmt = (
            select(Post, Channel)
            .join(Channel, Channel.id == Post.channel_id)
            .join(ChannelMember, ChannelMember.channel_id == Channel.id)
            .where(
                ChannelMember.user_id == user_id,
                ChannelMember.revoked_at.is_(None),
                Post.source == PostSourceEnum.service.value,
            )
        )
        if channel_id is not None:
            stmt = stmt.where(Post.channel_id == channel_id)
        if status is not None:
            stmt = stmt.where(Post.status == status)
        result = await self.db.execute(stmt.order_by(Post.created_at.desc(), Post.id.desc()).limit(limit))
        return [(post, channel) for post, channel in result.all()]

    async def list_recent_published(self, channel_id: int, limit: int) -> list[Post]:
        """Опубликованные посты канала любого источника — контекст для ИИ."""
        result = await self.db.execute(
            select(Post)
            .where(Post.channel_id == channel_id, Post.status == PostStatusEnum.published.value)
            .order_by(Post.published_at.desc().nulls_last(), Post.id.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def count_created_by(self, author_user_id: int, since: datetime) -> int:
        result = await self.db.execute(
            select(func.count(Post.id)).where(
                Post.author_user_id == author_user_id,
                Post.source == PostSourceEnum.service.value,
                Post.created_at >= since,
            )
        )
        return result.scalar() or 0

    # ─── Планировщик ──────────────────────────────────────────────────────────

    async def claim_due(self, now: datetime, limit: int) -> list[int]:
        """
        Атомарно забирает подошедшие посты: scheduled → publishing.

        FOR UPDATE SKIP LOCKED во вложенном SELECT: две транзакции не заберут
        один пост, а строки, занятые другим воркером, пропускаются без ожидания.
        Берутся только посты с подтверждённой текущей ревизией.
        """
        due = (
            select(Post.id)
            .where(
                Post.status == PostStatusEnum.scheduled.value,
                Post.source == PostSourceEnum.service.value,
                Post.publish_at <= now,
                Post.approved_revision == Post.revision,
            )
            .order_by(Post.publish_at, Post.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        stmt = (
            update(Post)
            .where(Post.id.in_(due), Post.status == PostStatusEnum.scheduled.value)
            .values(
                status=PostStatusEnum.publishing.value,
                attempts=Post.attempts + 1,
                updated_at=func.now(),
            )
            .returning(Post.id)
            .execution_options(synchronize_session=False)
        )
        result = await self.db.execute(stmt)
        return sorted(result.scalars().all())

    async def list_stuck_publishing(self, before: datetime, limit: int = 100) -> list[Post]:
        """Посты, застрявшие в publishing (воркер упал посреди отправки)."""
        result = await self.db.execute(
            select(Post)
            .where(Post.status == PostStatusEnum.publishing.value, Post.updated_at < before)
            .order_by(Post.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return list(result.scalars().all())

    async def delete_channel_copy(self, channel_id: int, telegram_message_id: int) -> None:
        """
        Убирает копию нашего же поста, сохранённую из channel_post раньше, чем
        издатель записал telegram_message_id (иначе — нарушение уникальности).
        """
        await self.db.execute(
            delete(Post).where(
                Post.channel_id == channel_id,
                Post.telegram_message_id == telegram_message_id,
                Post.source == PostSourceEnum.channel.value,
            )
        )

    # ─── Посты из канала ──────────────────────────────────────────────────────

    async def upsert_channel_post(
        self,
        channel_id: int,
        telegram_message_id: int,
        text: str,
        published_at: datetime,
        post_format: str = PostFormatEnum.text.value,
    ) -> None:
        """
        Пост из channel_post / edited_channel_post.

        Новый — сохраняется как source=channel. Уже известный (в том числе
        опубликованный сервисом и потом исправленный руками в Telegram) —
        обновляется только текст; источник и статус не трогаем. Исключение —
        rich-пост сервиса: его текст не перезаписывается.
        """
        stmt = (
            insert(Post)
            .values(
                channel_id=channel_id,
                telegram_message_id=telegram_message_id,
                text=text,
                format=post_format,
                source=PostSourceEnum.channel.value,
                status=PostStatusEnum.published.value,
                published_at=published_at,
            )
            .on_conflict_do_update(
                constraint=_UQ_CHANNEL_MESSAGE,
                set_={"text": text, "updated_at": func.now()},
                # Rich-пост сервиса хранит исходный HTML со ссылками на медиа (upload:N, URL) —
                # пересказ из Telegram с пометками [photo] его бы испортил
                where=or_(
                    Post.source != PostSourceEnum.service.value,
                    Post.format != PostFormatEnum.rich.value,
                ),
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
        post_format: str = PostFormatEnum.text.value,
    ) -> bool:
        """Пересланный боту пост. False — такой пост уже есть."""
        stmt = (
            insert(Post)
            .values(
                channel_id=channel_id,
                author_user_id=author_user_id,
                telegram_message_id=telegram_message_id,
                text=text,
                format=post_format,
                source=PostSourceEnum.import_.value,
                status=PostStatusEnum.published.value,
                published_at=published_at,
            )
            .on_conflict_do_nothing(constraint=_UQ_CHANNEL_MESSAGE)
            .returning(Post.id)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none() is not None

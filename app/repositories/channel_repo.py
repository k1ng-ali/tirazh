from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.channel import Channel
from app.models.channel_member import ChannelMember
from app.repositories.base_repo import BaseRepository


class ChannelRepository(BaseRepository):

    async def get(self, channel_id: int) -> Channel | None:
        result = await self.db.execute(select(Channel).where(Channel.id == channel_id))
        return result.scalar_one_or_none()

    async def get_by_telegram_id(self, telegram_chat_id: int) -> Channel | None:
        result = await self.db.execute(select(Channel).where(Channel.telegram_chat_id == telegram_chat_id))
        return result.scalar_one_or_none()

    async def upsert_bot_status(
        self,
        telegram_chat_id: int,
        title: str,
        username: str | None,
        bot_status: str,
        bot_can_post: bool,
        bot_can_edit: bool,
    ) -> Channel:
        values = {
            "title": title,
            "username": username,
            "bot_status": bot_status,
            "bot_can_post": bot_can_post,
            "bot_can_edit": bot_can_edit,
        }
        stmt = (
            insert(Channel)
            .values(telegram_chat_id=telegram_chat_id, **values)
            .on_conflict_do_update(
                index_elements=[Channel.telegram_chat_id],
                set_={**values, "updated_at": func.now()},
            )
            .returning(Channel)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one()

    async def get_for_member(self, user_id: int, channel_id: int) -> Channel | None:
        """Канал, если он привязан к пользователю (связь не отозвана)."""
        result = await self.db.execute(
            select(Channel)
            .join(ChannelMember, ChannelMember.channel_id == Channel.id)
            .where(
                Channel.id == channel_id,
                ChannelMember.user_id == user_id,
                ChannelMember.revoked_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def list_for_member(self, user_id: int) -> list[tuple[Channel, ChannelMember]]:
        result = await self.db.execute(
            select(Channel, ChannelMember)
            .join(ChannelMember, ChannelMember.channel_id == Channel.id)
            .where(ChannelMember.user_id == user_id, ChannelMember.revoked_at.is_(None))
            .order_by(Channel.title)
        )
        return [(channel, member) for channel, member in result.all()]

    async def update_bot_rights(
        self, channel_id: int, bot_status: str, bot_can_post: bool, bot_can_edit: bool
    ) -> None:
        await self.db.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(
                bot_status=bot_status,
                bot_can_post=bot_can_post,
                bot_can_edit=bot_can_edit,
                updated_at=func.now(),
            )
        )

    async def update_info(self, channel_id: int, title: str, username: str | None) -> None:
        await self.db.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(title=title, username=username, updated_at=func.now())
        )

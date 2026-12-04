from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.channel import Channel
from app.repositories.base_repo import BaseRepository


class ChannelRepository(BaseRepository):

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

    async def update_info(self, channel_id: int, title: str, username: str | None) -> None:
        await self.db.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(title=title, username=username, updated_at=func.now())
        )

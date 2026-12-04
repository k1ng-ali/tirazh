from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.models.channel_profile import ChannelProfile
from app.repositories.base_repo import BaseRepository


class ChannelProfileRepository(BaseRepository):

    async def get_by_channel(self, channel_id: int) -> ChannelProfile | None:
        result = await self.db.execute(select(ChannelProfile).where(ChannelProfile.channel_id == channel_id))
        return result.scalar_one_or_none()

    async def upsert(self, channel_id: int, values: dict[str, Any]) -> ChannelProfile:
        """Частичное обновление: меняются только переданные поля."""
        stmt = (
            insert(ChannelProfile)
            .values(channel_id=channel_id, **values)
            .on_conflict_do_update(
                index_elements=[ChannelProfile.channel_id],
                set_={**values, "updated_at": func.now()},
            )
            .returning(ChannelProfile)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one()

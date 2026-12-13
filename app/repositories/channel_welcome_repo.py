from sqlalchemy import select

from app.models.channel_welcome import ChannelWelcome
from app.repositories.base_repo import BaseRepository


class ChannelWelcomeRepository(BaseRepository):
    async def get_by_channel(self, channel_id: int) -> ChannelWelcome | None:
        result = await self.db.execute(select(ChannelWelcome).where(ChannelWelcome.channel_id == channel_id))
        return result.scalar_one_or_none()

    async def save(self, welcome: ChannelWelcome) -> ChannelWelcome:
        self.db.add(welcome)
        await self.db.flush()
        return welcome

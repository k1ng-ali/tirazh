from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.channel_member import ChannelMember
from app.models.user import User
from app.repositories.base_repo import BaseRepository


class ChannelMemberRepository(BaseRepository):

    async def get_active(self, user_id: int, channel_id: int) -> ChannelMember | None:
        result = await self.db.execute(
            select(ChannelMember).where(
                ChannelMember.user_id == user_id,
                ChannelMember.channel_id == channel_id,
                ChannelMember.revoked_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def list_active_telegram_ids(self, channel_id: int) -> list[int]:
        """Telegram ID всех авторов, у кого канал привязан (для уведомлений)."""
        result = await self.db.execute(
            select(User.telegram_user_id)
            .join(ChannelMember, ChannelMember.user_id == User.id)
            .where(ChannelMember.channel_id == channel_id, ChannelMember.revoked_at.is_(None))
        )
        return list(result.scalars().all())

    async def set_can_post(self, user_id: int, channel_id: int, can_post: bool) -> None:
        await self.db.execute(
            update(ChannelMember)
            .where(ChannelMember.user_id == user_id, ChannelMember.channel_id == channel_id)
            .values(can_post=can_post, verified_at=func.now())
        )

    async def revoke(self, user_id: int, channel_id: int, at: datetime) -> None:
        await self.db.execute(
            update(ChannelMember)
            .where(ChannelMember.user_id == user_id, ChannelMember.channel_id == channel_id)
            .values(can_post=False, revoked_at=at)
        )

    async def upsert(
        self,
        user_id: int,
        channel_id: int,
        role: str,
        can_post: bool,
        verified_at: datetime,
    ) -> ChannelMember:
        """Привязка или повторная проверка прав. Роль существующей связи не меняется."""
        stmt = (
            insert(ChannelMember)
            .values(
                user_id=user_id,
                channel_id=channel_id,
                role=role,
                can_post=can_post,
                verified_at=verified_at,
            )
            .on_conflict_do_update(
                constraint="uq_channel_members_user_id_channel_id",
                set_={"can_post": can_post, "verified_at": verified_at, "revoked_at": None},
            )
            .returning(ChannelMember)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one()

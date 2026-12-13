"""
Привязка каналов по апдейту my_chat_member (SPEC: «Telegram-бот и планировщик»).

Канал привязывается к тому, кто добавил бота, только если он допущен
(allowlist) и по getChatMember действительно администратор канала.
"""

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import InvalidInputError
from app.enums.channel import BotStatusEnum, LinkOutcomeEnum, MemberRoleEnum
from app.models.user import User
from app.policy.channel_policy import ChannelPolicy
from app.policy.rights_cache import rights_cache
from app.repositories.channel_member_repo import ChannelMemberRepository
from app.repositories.channel_profile_repo import ChannelProfileRepository
from app.repositories.channel_repo import ChannelRepository
from app.repositories.user_repo import UserRepository
from app.schemas.channel import (
    ChannelOut,
    ChannelProfileIn,
    ChannelProfileOut,
    ChannelProfileWithClockOut,
    ChannelsOut,
    ClockOut,
)
from app.schemas.telegram import TelegramUserIn
from app.services.user_service import is_telegram_id_allowed
from app.telegram import texts
from app.telegram.gateway import MemberRights, TelegramGateway

logger = logging.getLogger(__name__)


def clock_for(user: User) -> ClockOut:
    now = datetime.now(UTC)
    return ClockOut(now_utc=now, now_local=now.astimezone(ZoneInfo(user.timezone)), timezone=user.timezone)


class ChannelService:
    def __init__(self, db: AsyncSession, tg: TelegramGateway):
        self.db = db
        self.tg = tg
        self.repo = ChannelRepository(db=db)
        self.member_repo = ChannelMemberRepository(db=db)
        self.user_repo = UserRepository(db=db)
        self.profile_repo = ChannelProfileRepository(db=db)
        self.policy = ChannelPolicy(db=db, tg=tg)

    async def handle_bot_membership(
        self,
        telegram_chat_id: int,
        title: str,
        username: str | None,
        bot_rights: MemberRights,
        actor: TelegramUserIn,
    ) -> LinkOutcomeEnum:
        """Бота добавили в канал, поменяли ему права или удалили."""
        # Права в канале изменились — закэшированные ответы getChatMember устарели
        rights_cache.invalidate(telegram_chat_id)
        channel = await self.repo.upsert_bot_status(
            telegram_chat_id=telegram_chat_id,
            title=title,
            username=username,
            bot_status=bot_rights.status,
            bot_can_post=bot_rights.can_post,
            bot_can_edit=bot_rights.can_edit,
        )

        # ─── Бота убрали или сняли админку ────────────────────────────────────
        if not bot_rights.is_admin:
            recipients = await self.member_repo.list_active_telegram_ids(channel_id=channel.id)
            await self.db.commit()
            await self._notify_all(recipients, texts.bot_removed(title))
            return LinkOutcomeEnum.bot_removed

        # ─── Действие совершил не допущенный пользователь ─────────────────────
        if not is_telegram_id_allowed(actor.telegram_user_id):
            recipients = await self.member_repo.list_active_telegram_ids(channel_id=channel.id)
            await self.db.commit()
            if not recipients:
                # Чужой канал: бот общий, обслуживать посторонних в MVP не будем
                logger.info("Leaving channel %s added by non-allowed user", telegram_chat_id)
                await self.tg.leave_chat(chat_id=telegram_chat_id)
                return LinkOutcomeEnum.not_allowed
            await self._notify_all(recipients, texts.bot_rights_changed(title, bot_rights))
            return LinkOutcomeEnum.rights_updated

        # ─── Допущенный пользователь: проверяем, что он админ, и привязываем ──
        user = await self.user_repo.upsert_from_telegram(
            telegram_user_id=actor.telegram_user_id,
            username=actor.username,
            first_name=actor.first_name,
            is_allowed=True,
            timezone=settings.DEFAULT_TIMEZONE,
        )
        actor_rights = await self.tg.get_member_rights(
            chat_id=telegram_chat_id, user_id=actor.telegram_user_id
        )
        if not actor_rights.is_admin:
            await self.db.commit()
            await self.tg.notify(actor.telegram_user_id, texts.actor_not_admin(title))
            return LinkOutcomeEnum.not_admin

        existing = await self.member_repo.get_active(user_id=user.id, channel_id=channel.id)
        await self.member_repo.upsert(
            user_id=user.id,
            channel_id=channel.id,
            role=MemberRoleEnum.owner.value,
            can_post=actor_rights.can_post,
            verified_at=datetime.now(UTC),
        )
        await self.db.commit()
        await self.tg.notify(
            actor.telegram_user_id,
            texts.channel_linked(title, bot_rights, actor_rights, is_new=existing is None),
        )
        return LinkOutcomeEnum.linked

    # ─── Каналы и стайлгайд (MCP: list_channels, get/update_channel_profile) ──

    async def list_for_user(self, user_id: int) -> ChannelsOut:
        user = self.policy.ensure_user_allowed(await self.user_repo.get(user_id))
        rows = await self.repo.list_for_member(user_id=user.id)
        channels = [
            ChannelOut(
                id=channel.id,
                title=channel.title,
                username=channel.username,
                can_post=member.can_post
                and channel.bot_can_post
                and channel.bot_status == BotStatusEnum.administrator.value,
                can_edit=channel.bot_can_edit,
                role=member.role,
            )
            for channel, member in rows
        ]
        return ChannelsOut(clock=clock_for(user), channels=channels)

    async def get_profile(self, user_id: int, channel_id: int) -> ChannelProfileWithClockOut:
        user = self.policy.ensure_user_allowed(await self.user_repo.get(user_id))
        channel = await self.policy.get_channel(user_id=user.id, channel_id=channel_id)
        profile = await self.profile_repo.get_by_channel(channel.id)
        out = (
            ChannelProfileOut.model_validate(profile) if profile else ChannelProfileOut(channel_id=channel.id)
        )
        return ChannelProfileWithClockOut(profile=out, clock=clock_for(user))

    async def update_profile(
        self, user_id: int, channel_id: int, payload: ChannelProfileIn
    ) -> ChannelProfileOut:
        user = self.policy.ensure_user_allowed(await self.user_repo.get(user_id))
        channel = await self.policy.get_channel(user_id=user.id, channel_id=channel_id)
        values = payload.model_dump(exclude_unset=True)
        if not values:
            raise InvalidInputError(
                "Nothing to update",
                hint="Pass at least one of: language, tone, rubrics, hashtags, rules, examples, "
                "preferred_format.",
            )
        profile = await self.profile_repo.upsert(channel_id=channel.id, values=values)
        await self.db.commit()
        return ChannelProfileOut.model_validate(profile)

    async def _notify_all(self, telegram_user_ids: list[int], text: str) -> None:
        for telegram_user_id in telegram_user_ids:
            await self.tg.notify(telegram_user_id, text)

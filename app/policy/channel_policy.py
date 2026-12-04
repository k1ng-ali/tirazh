"""
Проверка прав (SPEC, принцип 5 и раздел «Безопасность»).

- get_channel: канал существует и привязан к пользователю. Чужой канал
  неотличим от несуществующего — «не найдено».
- ensure_can_post / ensure_can_edit: живая проверка getChatMember (с кэшем)
  и для бота, и для автора. Права пропали — состояние в БД обновляется,
  действие отклоняется с подсказкой, что делать.

Policy не делает бизнес-логику постов, только отвечает «можно / нельзя».
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, PermissionDeniedError
from app.models.channel import Channel
from app.models.user import User
from app.policy.rights_cache import RightsCache, rights_cache
from app.repositories.channel_member_repo import ChannelMemberRepository
from app.repositories.channel_repo import ChannelRepository
from app.services.user_service import is_telegram_id_allowed
from app.telegram.gateway import MemberRights, TelegramGateway

CHANNEL_NOT_FOUND_HINT = "Call list_channels to see the channels you can post to."


class ChannelPolicy:
    def __init__(self, db: AsyncSession, tg: TelegramGateway, cache: RightsCache = rights_cache):
        self.db = db
        self.tg = tg
        self.cache = cache
        self.channel_repo = ChannelRepository(db=db)
        self.member_repo = ChannelMemberRepository(db=db)

    # ─── Доступ к сервису ─────────────────────────────────────────────────────

    def ensure_user_allowed(self, user: User | None) -> User:
        if user is None or not is_telegram_id_allowed(user.telegram_user_id):
            raise PermissionDeniedError(
                "Access to the service is closed for this account",
                hint="The service is in private beta.",
            )
        return user

    # ─── Канал ────────────────────────────────────────────────────────────────

    async def get_channel(self, user_id: int, channel_id: int) -> Channel:
        channel = await self.channel_repo.get_for_member(user_id=user_id, channel_id=channel_id)
        if channel is None:
            raise NotFoundError("Channel not found", hint=CHANNEL_NOT_FOUND_HINT)
        return channel

    async def ensure_can_post(self, user: User, channel: Channel) -> None:
        bot_rights = await self._bot_rights(channel)
        if not bot_rights.can_post:
            raise PermissionDeniedError(
                f"The bot can't post in channel «{channel.title}»",
                hint="Ask the author to make the bot an admin with the 'Post messages' permission.",
            )
        await self._ensure_user_can_post(user, channel)

    async def ensure_can_edit(self, user: User, channel: Channel) -> None:
        bot_rights = await self._bot_rights(channel)
        if not bot_rights.can_edit:
            raise PermissionDeniedError(
                f"The bot can't edit messages in channel «{channel.title}»",
                hint="Ask the author to give the bot the 'Edit messages of others' permission.",
            )
        await self._ensure_user_can_post(user, channel)

    # ─── Внутреннее ───────────────────────────────────────────────────────────

    async def _rights(self, chat_id: int, user_id: int) -> MemberRights:
        rights = self.cache.get(chat_id, user_id)
        if rights is None:
            rights = await self.tg.get_member_rights(chat_id=chat_id, user_id=user_id)
            self.cache.set(chat_id, user_id, rights)
        return rights

    async def _bot_rights(self, channel: Channel) -> MemberRights:
        rights = await self._rights(channel.telegram_chat_id, self.tg.bot_id)
        if (rights.status, rights.can_post, rights.can_edit) != (
            channel.bot_status,
            channel.bot_can_post,
            channel.bot_can_edit,
        ):
            # my_chat_member мог потеряться (бот был выключен) — чиним состояние
            await self.channel_repo.update_bot_rights(
                channel_id=channel.id,
                bot_status=rights.status,
                bot_can_post=rights.can_post,
                bot_can_edit=rights.can_edit,
            )
            await self.db.commit()
        return rights

    async def _ensure_user_can_post(self, user: User, channel: Channel) -> None:
        rights = await self._rights(channel.telegram_chat_id, user.telegram_user_id)
        if rights.can_post:
            return

        if rights.is_admin:
            await self.member_repo.set_can_post(user_id=user.id, channel_id=channel.id, can_post=False)
            await self.db.commit()
            raise PermissionDeniedError(
                f"You don't have the 'Post messages' permission in channel «{channel.title}»",
                hint="Ask the channel owner to grant it, then try again in a few minutes.",
            )

        # Больше не админ — связь закрываем, канал пропадёт из list_channels
        await self.member_repo.revoke(user_id=user.id, channel_id=channel.id, at=datetime.now(UTC))
        await self.db.commit()
        raise NotFoundError("Channel not found", hint=CHANNEL_NOT_FOUND_HINT)

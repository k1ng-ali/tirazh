"""
Адаптер Telegram: единственное место, откуда доменные сервисы ходят в Bot API.

Сервисы получают TelegramGateway через конструктор и не знают про aiogram.
В unit-тестах вместо него — AsyncMock.
"""

import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ChatMemberAdministrator, ChatMemberOwner, LinkPreviewOptions

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MemberRights:
    """Права участника канала (пользователя или бота) по данным Telegram."""

    # creator / administrator / member / restricted / left / kicked
    status: str
    is_admin: bool
    can_post: bool
    can_edit: bool

    @classmethod
    def from_member(cls, member) -> "MemberRights":
        if isinstance(member, ChatMemberOwner):
            return cls(status=member.status, is_admin=True, can_post=True, can_edit=True)
        if isinstance(member, ChatMemberAdministrator):
            return cls(
                status=member.status,
                is_admin=True,
                can_post=bool(member.can_post_messages),
                can_edit=bool(member.can_edit_messages),
            )
        return cls(status=member.status, is_admin=False, can_post=False, can_edit=False)

    @classmethod
    def none(cls) -> "MemberRights":
        return cls(status="left", is_admin=False, can_post=False, can_edit=False)


class TelegramGateway:
    def __init__(self, bot: Bot):
        self.bot = bot

    @property
    def bot_id(self) -> int:
        """ID бота из токена — для getChatMember по самому боту."""
        return self.bot.id

    async def get_member_rights(self, chat_id: int, user_id: int) -> MemberRights:
        """getChatMember. Чат или пользователь недоступны — прав нет."""
        try:
            member = await self.bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("getChatMember failed chat=%s user=%s: %s", chat_id, user_id, exc)
            return MemberRights.none()
        return MemberRights.from_member(member)

    async def notify(self, telegram_user_id: int, text: str) -> bool:
        """
        Сообщение автору в личку. False — не доставлено: пользователь не нажимал
        /start или заблокировал бота. Это не ошибка сервиса.
        """
        try:
            await self.bot.send_message(
                chat_id=telegram_user_id,
                text=text,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            logger.info("notify failed user=%s: %s", telegram_user_id, exc)
            return False
        return True

    async def leave_chat(self, chat_id: int) -> None:
        try:
            await self.bot.leave_chat(chat_id=chat_id)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("leaveChat failed chat=%s: %s", chat_id, exc)

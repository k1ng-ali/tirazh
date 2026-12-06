"""
Адаптер Telegram: единственное место, откуда доменные сервисы ходят в Bot API.

Сервисы получают TelegramGateway через конструктор и не знают про aiogram.
В unit-тестах вместо него — AsyncMock.
"""

import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import (
    BufferedInputFile,
    ChatMemberAdministrator,
    ChatMemberOwner,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LinkPreviewOptions,
    Message,
)

from app.telegram.renderer import RenderedPost, RenderModeEnum

logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    """
    Сообщение не доставлено. Сам DeliveryError — постоянная ошибка: пользователь
    не нажимал /start, бот удалён из канала, чат не найден, плохой запрос.
    Повтор не поможет.
    """


class TransientDeliveryError(DeliveryError):
    """Временная ошибка: сеть, 5xx Telegram. Можно повторить позже."""


class RetryAfterError(TransientDeliveryError):
    """429 Too Many Requests: повторить через retry_after секунд."""

    def __init__(self, message: str, retry_after: float):
        super().__init__(message)
        self.retry_after = retry_after


def _delivery_error(exc: TelegramAPIError) -> DeliveryError:
    """Ошибка Telegram → постоянная или временная ошибка доставки."""
    if isinstance(exc, TelegramRetryAfter):
        return RetryAfterError(str(exc), retry_after=exc.retry_after)
    if isinstance(exc, TelegramEntityTooLarge):
        return DeliveryError(str(exc))
    if isinstance(exc, TelegramNetworkError | TelegramServerError):
        return TransientDeliveryError(str(exc))
    return DeliveryError(str(exc))


class ReplaceNeededError(Exception):
    """Сообщение нельзя отредактировать на месте (сменился тип), нужно отправить заново."""


@dataclass(frozen=True)
class SentMessage:
    message_id: int
    # file_id загруженной картинки — чтобы не загружать её повторно
    photo_file_id: str | None = None


def _link_preview(rendered: RenderedPost) -> LinkPreviewOptions:
    if rendered.mode == RenderModeEnum.text_with_image_preview:
        return LinkPreviewOptions(url=rendered.image_url, prefer_large_media=True, show_above_text=True)
    return LinkPreviewOptions(is_disabled=True)


def _photo(rendered: RenderedPost, photo_bytes: bytes | None):
    if photo_bytes is not None:
        return BufferedInputFile(photo_bytes, filename="image")
    if rendered.image_file_id:
        return rendered.image_file_id
    return rendered.image_url


def _sent(message: Message | bool) -> SentMessage | None:
    if not isinstance(message, Message):
        return None
    file_id = message.photo[-1].file_id if message.photo else None
    return SentMessage(message_id=message.message_id, photo_file_id=file_id)


def _member_list_inaccessible(exc: TelegramBadRequest) -> bool:
    return "member list is inaccessible" in str(exc).lower()


def _not_modified(exc: TelegramBadRequest) -> bool:
    return "message is not modified" in str(exc).lower()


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
        """
        getChatMember. Чат или пользователь недоступны — прав нет.
        Сеть, 5xx или 429 — TransientDeliveryError: «прав нет» тут было бы неправдой.
        """
        try:
            member = await self.bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        except TelegramBadRequest as exc:
            if _member_list_inaccessible(exc):
                # Часть каналов не отдаёт участника по одному даже боту-админу,
                # а список администраторов — отдаёт
                return await self._rights_from_admin_list(chat_id, user_id)
            logger.warning("getChatMember failed chat=%s user=%s: %s", chat_id, user_id, exc)
            return MemberRights.none()
        except TelegramForbiddenError as exc:
            logger.warning("getChatMember failed chat=%s user=%s: %s", chat_id, user_id, exc)
            return MemberRights.none()
        except TelegramAPIError as exc:
            raise _delivery_error(exc) from exc
        return MemberRights.from_member(member)

    async def _rights_from_admin_list(self, chat_id: int, user_id: int) -> MemberRights:
        """getChatAdministrators: нет в списке — не админ (для наших проверок этого достаточно)."""
        try:
            admins = await self.bot.get_chat_administrators(chat_id=chat_id)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("getChatAdministrators failed chat=%s: %s", chat_id, exc)
            return MemberRights.none()
        except TelegramAPIError as exc:
            raise _delivery_error(exc) from exc
        for member in admins:
            if member.user.id == user_id:
                return MemberRights.from_member(member)
        return MemberRights.none()

    async def notify(self, telegram_user_id: int, text: str) -> bool:
        """
        Сообщение автору в личку (HTML). False — не доставлено: пользователь не
        нажимал /start, заблокировал бота, сбой сети. Это не ошибка сервиса.
        """
        try:
            await self.bot.send_message(
                chat_id=telegram_user_id,
                text=text,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except TelegramAPIError as exc:
            # Сеть и 429 тоже: уведомление не должно ронять вызывающий код
            logger.info("notify failed user=%s: %s", telegram_user_id, exc)
            return False
        return True

    # ─── Отрисованный пост (превью в личке и публикация в канал) ──────────────

    async def send_rendered(
        self,
        chat_id: int,
        rendered: RenderedPost,
        reply_markup: InlineKeyboardMarkup | None = None,
        photo_bytes: bytes | None = None,
    ) -> SentMessage:
        """
        DeliveryError — постоянная ошибка; TransientDeliveryError — временная
        (RetryAfterError — 429 с retry_after).
        """
        try:
            if rendered.mode == RenderModeEnum.photo:
                message = await self.bot.send_photo(
                    chat_id=chat_id,
                    photo=_photo(rendered, photo_bytes),
                    caption=rendered.html or None,
                    reply_markup=reply_markup,
                )
            else:
                message = await self.bot.send_message(
                    chat_id=chat_id,
                    text=rendered.html,
                    link_preview_options=_link_preview(rendered),
                    reply_markup=reply_markup,
                )
        except TelegramAPIError as exc:
            raise _delivery_error(exc) from exc
        return _sent(message)

    async def edit_rendered(
        self,
        chat_id: int,
        message_id: int,
        rendered: RenderedPost,
        reply_markup: InlineKeyboardMarkup | None = None,
        photo_bytes: bytes | None = None,
    ) -> SentMessage:
        """
        Правка на месте. ReplaceNeededError — если сообщение другого типа
        (было фото, стал текст) или его уже нельзя править.
        """
        try:
            if rendered.mode != RenderModeEnum.photo:
                message = await self.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=rendered.html,
                    link_preview_options=_link_preview(rendered),
                    reply_markup=reply_markup,
                )
            elif photo_bytes is not None:
                message = await self.bot.edit_message_media(
                    chat_id=chat_id,
                    message_id=message_id,
                    media=InputMediaPhoto(
                        media=_photo(rendered, photo_bytes), caption=rendered.html or None, parse_mode="HTML"
                    ),
                    reply_markup=reply_markup,
                )
            else:
                message = await self.bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=message_id,
                    caption=rendered.html or None,
                    reply_markup=reply_markup,
                )
        except TelegramBadRequest as exc:
            if _not_modified(exc):
                return SentMessage(message_id=message_id)
            raise ReplaceNeededError(str(exc)) from exc
        except TelegramAPIError as exc:
            raise _delivery_error(exc) from exc
        return _sent(message) or SentMessage(message_id=message_id)

    async def edit_markup(
        self, chat_id: int, message_id: int, reply_markup: InlineKeyboardMarkup | None
    ) -> None:
        try:
            await self.bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id, reply_markup=reply_markup
            )
        except TelegramBadRequest as exc:
            if not _not_modified(exc):
                logger.info("editMessageReplyMarkup failed chat=%s msg=%s: %s", chat_id, message_id, exc)
        except TelegramForbiddenError as exc:
            logger.info("editMessageReplyMarkup forbidden chat=%s: %s", chat_id, exc)

    async def discard_message(self, chat_id: int, message_id: int) -> None:
        """Удалить сообщение; если нельзя (старше 48 часов) — хотя бы убрать кнопки."""
        try:
            await self.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            await self.edit_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)

    async def leave_chat(self, chat_id: int) -> None:
        try:
            await self.bot.leave_chat(chat_id=chat_id)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("leaveChat failed chat=%s: %s", chat_id, exc)

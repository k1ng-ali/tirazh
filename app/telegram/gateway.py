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
    EphemeralMessageParameters,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    InputRichMessage,
    InputRichMessageMedia,
    LinkPreviewOptions,
    Message,
)

from app.telegram.renderer import RenderedPost, RenderModeEnum
from app.telegram.rich import media_file_ids, with_media_refs

logger = logging.getLogger(__name__)

# Загрузка видео до 50 МБ идёт дольше обычного запроса (по умолчанию 60 с)
UPLOAD_TIMEOUT_SECONDS = 300


class DeliveryError(Exception):
    """
    Сообщение не доставлено. Сам DeliveryError — постоянная ошибка: пользователь
    не нажимал /start, бот удалён из канала, чат не найден, плохой запрос.
    Повтор не поможет.
    """


class RejectedError(DeliveryError):
    """400 Bad Request: Telegram не принял само сообщение (разметка, медиа) — надо править пост."""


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
    if isinstance(exc, TelegramBadRequest):
        return RejectedError(str(exc))
    return DeliveryError(str(exc))


class ReplaceNeededError(Exception):
    """Сообщение нельзя отредактировать на месте (сменился тип), нужно отправить заново."""


@dataclass(frozen=True)
class SentMessage:
    message_id: int
    # file_id фото или видео из ответа — чтобы не загружать файл повторно
    file_id: str | None = None
    # Для rich-сообщения — file_id его фото и видео по порядку
    media_file_ids: tuple[str, ...] = ()


def _link_preview(rendered: RenderedPost) -> LinkPreviewOptions:
    if rendered.mode == RenderModeEnum.text_with_image_preview:
        return LinkPreviewOptions(url=rendered.media_url, prefer_large_media=True, show_above_text=True)
    return LinkPreviewOptions(is_disabled=True)


def _media_file(rendered: RenderedPost, media_bytes: bytes | None):
    """Байты (первая загрузка), иначе file_id, иначе URL."""
    if media_bytes is not None:
        filename = "video.mp4" if rendered.mode == RenderModeEnum.video else "image"
        return BufferedInputFile(media_bytes, filename=filename)
    return rendered.file_id or rendered.media_url


def _input_media(rendered: RenderedPost, media_bytes: bytes | None) -> InputMediaPhoto | InputMediaVideo:
    caption = rendered.html or None
    if rendered.mode == RenderModeEnum.video:
        return InputMediaVideo(
            media=_media_file(rendered, media_bytes),
            caption=caption,
            parse_mode="HTML",
            supports_streaming=True,
        )
    return InputMediaPhoto(media=_media_file(rendered, media_bytes), caption=caption, parse_mode="HTML")


def _rich_message(rendered: RenderedPost) -> InputRichMessage:
    """HTML с tg://…?id=mN вместо src и файлы к этим id (file_id или URL)."""
    html, ids = with_media_refs(rendered.html)
    if len(ids) != len(rendered.rich_media):
        raise RejectedError(f"Rich post has {len(ids)} media tags but {len(rendered.rich_media)} media files")
    media = []
    for media_id, item in zip(ids, rendered.rich_media, strict=True):
        if item.kind == "video":
            input_media = InputMediaVideo(media=item.source, supports_streaming=True)
        else:
            input_media = InputMediaPhoto(media=item.source)
        media.append(InputRichMessageMedia(id=media_id, media=input_media))
    return InputRichMessage(html=html, media=media or None)


def _timeout(media_bytes: bytes | None) -> int | None:
    return UPLOAD_TIMEOUT_SECONDS if media_bytes is not None else None


def _sent(message: Message | bool) -> SentMessage | None:
    if not isinstance(message, Message):
        return None
    file_id = None
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.video is not None:
        file_id = message.video.file_id
    rich_ids = tuple(media_file_ids(message.rich_message)) if message.rich_message is not None else ()
    return SentMessage(message_id=message.message_id, file_id=file_id, media_file_ids=rich_ids)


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
    # Право «приветственные сообщения»: без него ephemeral-приветствие не отправить (SPEC 1.4)
    can_welcome: bool = False

    @classmethod
    def from_member(cls, member) -> "MemberRights":
        if isinstance(member, ChatMemberOwner):
            return cls(status=member.status, is_admin=True, can_post=True, can_edit=True, can_welcome=True)
        if isinstance(member, ChatMemberAdministrator):
            return cls(
                status=member.status,
                is_admin=True,
                can_post=bool(member.can_post_messages),
                can_edit=bool(member.can_edit_messages),
                can_welcome=bool(member.can_send_welcome_messages),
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
        media_bytes: bytes | None = None,
    ) -> SentMessage:
        """
        DeliveryError — постоянная ошибка; TransientDeliveryError — временная
        (RetryAfterError — 429 с retry_after).
        """
        try:
            if rendered.mode == RenderModeEnum.photo:
                message = await self.bot.send_photo(
                    chat_id=chat_id,
                    photo=_media_file(rendered, media_bytes),
                    caption=rendered.html or None,
                    reply_markup=reply_markup,
                    request_timeout=_timeout(media_bytes),
                )
            elif rendered.mode == RenderModeEnum.rich:
                message = await self.bot.send_rich_message(
                    chat_id=chat_id, rich_message=_rich_message(rendered), reply_markup=reply_markup
                )
            elif rendered.mode == RenderModeEnum.video:
                message = await self.bot.send_video(
                    chat_id=chat_id,
                    video=_media_file(rendered, media_bytes),
                    caption=rendered.html or None,
                    supports_streaming=True,
                    reply_markup=reply_markup,
                    request_timeout=_timeout(media_bytes),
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

    async def send_ephemeral(
        self,
        chat_id: int,
        receiver_user_id: int,
        rendered: RenderedPost,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        """
        Rich-сообщение в канал, которое видит только receiver_user_id (приветствие, SPEC 1.4).

        В канале Telegram принимает его только сразу после подписки и только от
        бота с правом «приветственные сообщения». Ошибки — как у send_rendered;
        доставка подписчику не гарантирована, даже если Telegram ответил ok.
        """
        if rendered.mode != RenderModeEnum.rich:
            raise ValueError("Ephemeral messages are sent as rich messages only")
        try:
            await self.bot.send_rich_message(
                chat_id=chat_id,
                rich_message=_rich_message(rendered),
                reply_markup=reply_markup,
                ephemeral_message_parameters=EphemeralMessageParameters(receiver_user_id=receiver_user_id),
            )
        except TelegramAPIError as exc:
            raise _delivery_error(exc) from exc

    async def edit_rendered(
        self,
        chat_id: int,
        message_id: int,
        rendered: RenderedPost,
        reply_markup: InlineKeyboardMarkup | None = None,
        media_bytes: bytes | None = None,
        keep_media: bool = False,
    ) -> SentMessage:
        """
        Правка на месте. ReplaceNeededError — если сообщение другого типа
        (было фото, стал текст) или его уже нельзя править.

        Фото и видео: editMessageMedia меняет файл и подпись разом (превью — файл
        мог смениться); keep_media=True — только подпись (опубликованный пост).
        """
        try:
            if rendered.mode == RenderModeEnum.rich:
                message = await self.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=_rich_message(rendered),
                    reply_markup=reply_markup,
                )
            elif not rendered.has_media_file:
                message = await self.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=rendered.html,
                    link_preview_options=_link_preview(rendered),
                    reply_markup=reply_markup,
                )
            elif not keep_media:
                message = await self.bot.edit_message_media(
                    chat_id=chat_id,
                    message_id=message_id,
                    media=_input_media(rendered, media_bytes),
                    reply_markup=reply_markup,
                    request_timeout=_timeout(media_bytes),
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

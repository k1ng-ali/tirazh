"""
Приветствие новым подписчикам канала (SPEC 1.4).

- ИИ настраивает его через MCP (set_channel_welcome): Rich HTML как у rich-поста
  и url-кнопки под сообщением. Автор сразу получает превью в личку.
- При подписке (chat_member: не участник → участник) бот отправляет приветствие
  ephemeral-сообщением: его видит только новый подписчик, в ленте канала.
- Telegram принимает такое сообщение только от бота с правом «приветственные
  сообщения». Ошибку отправки сохраняем и сообщаем автору один раз.
- Подстановки в тексте и подписях кнопок: {name} — имя подписчика, {full_name} —
  имя и фамилия, {channel} — название канала. В превью — данные автора.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidInputError
from app.enums.post_format import PostFormatEnum
from app.enums.welcome import WelcomeOutcomeEnum
from app.models.channel import Channel
from app.models.channel_welcome import ChannelWelcome
from app.models.user import User
from app.policy.channel_policy import ChannelPolicy
from app.repositories.channel_repo import ChannelRepository
from app.repositories.channel_welcome_repo import ChannelWelcomeRepository
from app.repositories.user_repo import UserRepository
from app.schemas.welcome import WelcomeButton, WelcomeIn, WelcomeOut, WelcomeWithWarningsOut
from app.services.media_upload_service import MediaUploadService
from app.telegram import texts
from app.telegram.gateway import DeliveryError, RejectedError, TelegramGateway, TransientDeliveryError
from app.telegram.renderer import RenderedPost, render_post
from app.telegram.rich import RichMediaRef, sanitize_rich_html

logger = logging.getLogger(__name__)

# Ошибки Telegram, которые значат «нет права на приветствия»
NO_RIGHT_MARKERS = ("BOT_NOT_ADMIN", "NOT ENOUGH RIGHTS", "CHAT_ADMIN_REQUIRED")

NO_RIGHT_WARNING = (
    "The bot doesn't have the 'Welcome messages' admin permission in this channel, so Telegram "
    "won't deliver the welcome. Ask the user to enable it: channel -> Administrators -> the bot."
)


@dataclass(frozen=True)
class _Media:
    """Медиа приветствия в виде, который понимает render_post."""

    kind: str
    url: str | None
    upload_id: int | None
    file_id: str | None


def _media_list(welcome: ChannelWelcome) -> list[_Media]:
    return [
        _Media(kind=m["kind"], url=m.get("url"), upload_id=m.get("upload_id"), file_id=m.get("file_id"))
        for m in welcome.media
    ]


PLACEHOLDERS = ("name", "full_name", "channel")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
# Подпись кнопки в Telegram — до 64 символов, имя может быть длинным
BUTTON_TEXT_LIMIT = 64


@dataclass(frozen=True)
class Recipient:
    """Кому приветствие: подписчик (или автор — в превью)."""

    first_name: str
    last_name: str | None = None

    def values(self, channel_title: str) -> dict[str, str]:
        full_name = " ".join(part for part in (self.first_name, self.last_name) if part)
        return {"name": self.first_name, "full_name": full_name, "channel": channel_title}


def fill_placeholders(text: str, values: dict[str, str], html: bool) -> str:
    """{name} и другие известные подстановки → значения; в HTML — экранированные."""

    def value(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            return match.group(0)
        return escape(values[key]) if html else values[key]

    return _PLACEHOLDER.sub(value, text)


def unknown_placeholders(texts: list[str]) -> list[str]:
    found = {key for text in texts for key in _PLACEHOLDER.findall(text)}
    return sorted(found - set(PLACEHOLDERS))


def render_welcome(welcome: ChannelWelcome, values: dict[str, str]) -> RenderedPost:
    html = fill_placeholders(welcome.html, values, html=True)
    return render_post(html, _media_list(welcome), PostFormatEnum.rich.value)


def welcome_keyboard(buttons: list[list[dict]], values: dict[str, str]) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=fill_placeholders(b["text"], values, html=False)[:BUTTON_TEXT_LIMIT], url=b["url"]
                )
                for b in row
            ]
            for row in buttons
        ]
    )


def _no_right(error: str) -> bool:
    upper = error.upper()
    return any(marker in upper for marker in NO_RIGHT_MARKERS)


class WelcomeService:
    def __init__(self, db: AsyncSession, tg: TelegramGateway):
        self.db = db
        self.tg = tg
        self.repo = ChannelWelcomeRepository(db=db)
        self.channel_repo = ChannelRepository(db=db)
        self.user_repo = UserRepository(db=db)
        self.uploads = MediaUploadService(db=db)
        self.policy = ChannelPolicy(db=db, tg=tg)

    # ─── MCP: get / set ───────────────────────────────────────────────────────

    async def get(self, user_id: int, channel_id: int) -> WelcomeOut:
        user = self.policy.ensure_user_allowed(await self.user_repo.get(user_id))
        channel = await self.policy.get_channel(user_id=user.id, channel_id=channel_id)
        welcome = await self.repo.get_by_channel(channel.id)
        return self._out(channel, welcome, await self._bot_can_welcome(channel))

    async def set(self, user_id: int, channel_id: int, payload: WelcomeIn) -> WelcomeWithWarningsOut:
        user = self.policy.ensure_user_allowed(await self.user_repo.get(user_id))
        channel = await self.policy.get_channel(user_id=user.id, channel_id=channel_id)
        await self.policy.ensure_can_post(user, channel)

        welcome = await self.repo.get_by_channel(channel.id)
        if welcome is None and payload.text is None:
            raise InvalidInputError(
                "The channel has no welcome message yet",
                hint="Pass text (Rich HTML) to create it.",
            )
        if payload.text is None and payload.buttons is None and payload.enabled is None:
            raise InvalidInputError("Nothing to update", hint="Pass at least one of: text, buttons, enabled.")

        warnings: list[str] = []
        if welcome is None:
            welcome = ChannelWelcome(channel_id=channel.id, media=[], buttons=[], enabled=True, sent_count=0)
        if payload.text is not None:
            rich = sanitize_rich_html(payload.text)
            warnings += rich.warnings
            welcome.media = await self._media(user, rich.media, reuse=list(welcome.media or []))
            welcome.html = rich.html
        if payload.buttons is not None:
            welcome.buttons = [[button.model_dump() for button in row] for row in payload.buttons]
        if payload.enabled is not None:
            welcome.enabled = payload.enabled
        welcome.author_user_id = user.id
        # Новая версия — старая ошибка больше не про неё
        welcome.last_error = None
        welcome.error_notified_at = None
        await self.repo.save(welcome)
        await self.db.commit()

        unknown = unknown_placeholders([welcome.html] + [b["text"] for row in welcome.buttons for b in row])
        if unknown:
            names = ", ".join("{" + key + "}" for key in unknown)
            known = ", ".join("{" + key + "}" for key in PLACEHOLDERS)
            warnings.append(f"Unknown placeholders {names} are sent as is. Supported: {known}.")
        can_welcome = await self._bot_can_welcome(channel)
        if can_welcome is False and welcome.enabled:
            warnings.append(NO_RIGHT_WARNING)
        warnings += await self._preview(welcome, channel, user)
        return WelcomeWithWarningsOut(welcome=self._out(channel, welcome, can_welcome), warnings=warnings)

    # ─── Бот: подписка на канал ───────────────────────────────────────────────

    async def on_subscribed(
        self, telegram_chat_id: int, telegram_user_id: int, recipient: Recipient
    ) -> WelcomeOutcomeEnum:
        channel = await self.channel_repo.get_by_telegram_id(telegram_chat_id)
        if channel is None:
            return WelcomeOutcomeEnum.skipped
        welcome = await self.repo.get_by_channel(channel.id)
        if welcome is None or not welcome.enabled:
            return WelcomeOutcomeEnum.skipped

        values = recipient.values(channel.title)
        try:
            await self.tg.send_ephemeral(
                telegram_chat_id,
                telegram_user_id,
                render_welcome(welcome, values),
                welcome_keyboard(welcome.buttons, values),
            )
        except TransientDeliveryError as exc:
            # Сеть или 429: окно для приветствия короткое, повторять не будем
            logger.warning("Welcome not sent chat=%s (transient): %s", telegram_chat_id, exc)
            return WelcomeOutcomeEnum.failed
        except DeliveryError as exc:
            await self._record_failure(welcome, channel, str(exc))
            return WelcomeOutcomeEnum.failed

        welcome.sent_count += 1
        welcome.last_error = None
        welcome.error_notified_at = None
        await self.db.commit()
        return WelcomeOutcomeEnum.sent

    # ─── Внутреннее ───────────────────────────────────────────────────────────

    async def _record_failure(self, welcome: ChannelWelcome, channel: Channel, error: str) -> None:
        logger.info("Welcome rejected chat=%s: %s", channel.telegram_chat_id, error)
        welcome.last_error = error[:500]
        if welcome.error_notified_at is None and welcome.author_user_id is not None:
            author = await self.user_repo.get(welcome.author_user_id)
            if author is not None:
                await self.tg.notify(
                    author.telegram_user_id, texts.welcome_failed(channel.title, _no_right(error))
                )
            welcome.error_notified_at = datetime.now(UTC)
        await self.db.commit()

    async def _media(self, user: User, refs: list[RichMediaRef], reuse: list[dict]) -> list[dict]:
        """<img>/<video> из HTML → медиа по порядку; известные file_id переиспользуем."""
        known = {
            (m["kind"], m.get("url"), m.get("upload_id")): m.get("file_id") for m in reuse if m.get("file_id")
        }
        media = []
        for ref in refs:
            file_id = known.get((ref.kind, ref.url, ref.upload_id))
            if ref.upload_id is not None:
                upload = await self.uploads.get(user.id, ref.upload_id)
                if upload.kind != ref.kind:
                    tag = "<video>" if upload.kind == "video" else "<img>"
                    raise InvalidInputError(
                        f"Upload {upload.id} is a {upload.kind}, not a {ref.kind}",
                        hint=f'Use {tag} for it: src="upload:{upload.id}".',
                    )
                file_id = upload.file_id
            media.append({"kind": ref.kind, "url": ref.url, "upload_id": ref.upload_id, "file_id": file_id})
        return media

    async def _preview(self, welcome: ChannelWelcome, channel: Channel, author: User) -> list[str]:
        """Превью в личку автора: подпись и само приветствие с кнопками."""
        chat_id = author.telegram_user_id
        values = Recipient(first_name=author.first_name or author.username or "друг").values(channel.title)
        await self.tg.notify(chat_id, texts.welcome_preview(channel.title, welcome.enabled))
        try:
            sent = await self.tg.send_rendered(
                chat_id, render_welcome(welcome, values), welcome_keyboard(welcome.buttons, values)
            )
        except RejectedError as exc:
            return [f"Telegram rejected the welcome preview: {exc}. Fix it with set_channel_welcome."]
        except DeliveryError:
            return [
                "Preview was not delivered to the user in Telegram. "
                "Ask them to open the bot and press /start."
            ]
        # file_id медиа из ответа: подписчикам файл уйдёт без повторной загрузки
        if len(sent.media_file_ids) == len(welcome.media) and any(
            not m.get("file_id") for m in welcome.media
        ):
            welcome.media = [
                {**m, "file_id": m.get("file_id") or file_id}
                for m, file_id in zip(welcome.media, sent.media_file_ids, strict=True)
            ]
            await self.db.commit()
        return []

    async def _bot_can_welcome(self, channel: Channel) -> bool | None:
        try:
            rights = await self.tg.get_member_rights(chat_id=channel.telegram_chat_id, user_id=self.tg.bot_id)
        except DeliveryError:
            return None
        return rights.can_welcome

    @staticmethod
    def _out(channel: Channel, welcome: ChannelWelcome | None, can_welcome: bool | None) -> WelcomeOut:
        if welcome is None:
            return WelcomeOut(channel_id=channel.id, configured=False, bot_can_send_welcome=can_welcome)
        return WelcomeOut(
            channel_id=channel.id,
            configured=True,
            text=welcome.html,
            buttons=[[WelcomeButton(**b) for b in row] for row in welcome.buttons],
            enabled=welcome.enabled,
            sent_count=welcome.sent_count,
            last_error=welcome.last_error,
            bot_can_send_welcome=can_welcome,
        )

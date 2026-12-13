"""
Посты сервиса: черновик → подтверждение → очередь (SPEC: «Основной сценарий»).

Каждый метод соответствует MCP-инструменту или кнопке превью:

| Метод            | Кто вызывает                 |
|------------------|------------------------------|
| create_draft     | create_draft                 |
| update_draft     | update_draft                 |
| publish_draft    | publish_draft                |
| schedule_draft   | schedule_draft               |
| approve          | кнопки превью (шаг 4)        |
| cancel           | cancel_post, кнопка «Отменить» |
| edit_published_post | edit_published_post       |
| list_posts       | list_posts                   |
| get_recent_posts | get_recent_posts             |

Подтверждение привязано к ревизии (SPEC 1.1): публиковать можно, только если
approved_revision == revision. Без require_approval пост подтверждается сам.
Отправку в канал делает издатель (PublisherService, воркер шага 5).
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, InvalidInputError, NotFoundError, StalePreviewError
from app.enums.post_event_type import PostEventTypeEnum as E
from app.enums.post_format import FormatPreferenceEnum
from app.enums.post_format import PostFormatEnum as F
from app.enums.post_source import PostSourceEnum
from app.enums.post_status import PostStatusEnum as S
from app.models.channel import Channel
from app.models.media import PostMedia
from app.models.post import Post
from app.models.user import User
from app.policy.channel_policy import ChannelPolicy
from app.policy.quota import QuotaService
from app.repositories.channel_profile_repo import ChannelProfileRepository
from app.repositories.post_event_repo import PostEventRepository
from app.repositories.post_repo import PostRepository
from app.repositories.user_repo import UserRepository
from app.schemas.media import MediaIn, MediaOut
from app.schemas.post import DraftCreateIn, DraftUpdateIn, PostOut, PostWithWarningsOut, RecentPostOut
from app.services.format_hints import format_hints
from app.services.media_upload_service import MediaUploadService
from app.services.post_state import ensure_editable, ensure_transition
from app.services.preview_service import PreviewService, remember_file_ids
from app.telegram.formatting import CAPTION_LIMIT, MediaSpec, validate_post_content
from app.telegram.gateway import DeliveryError, ReplaceNeededError, TelegramGateway
from app.telegram.links import post_link
from app.telegram.preview_keyboard import status_text
from app.telegram.renderer import RenderModeEnum, render_post
from app.telegram.rich import RichMediaRef, sanitize_rich_html

RECENT_POSTS_LIMIT = 20
POST_NOT_FOUND_HINT = "Call list_posts to see your drafts and scheduled posts."

# edit_published_post: почему вид сообщения сменился и как этого избежать
_MODE_CHANGE_HINT = {
    RenderModeEnum.photo: (
        f"The post is a photo with a caption, the caption can be at most {CAPTION_LIMIT} characters. "
        "Shorten the text, or create a new post with create_draft."
    ),
    RenderModeEnum.text_with_image_preview: (
        f"The post is text with an image preview above it, keep the text longer than {CAPTION_LIMIT} "
        "characters, or create a new post with create_draft."
    ),
    RenderModeEnum.video: (
        f"The post is a video with a caption, the caption can be at most {CAPTION_LIMIT} characters. "
        "Shorten the text, or create a new post with create_draft."
    ),
    RenderModeEnum.text: "Media can't be added to a published post. Create a new post with create_draft.",
}


@dataclass
class _Content:
    """Проверенные текст и медиа поста."""

    html: str
    media: list[PostMedia]
    warnings: list[str]


def _media_spec(media: list[PostMedia]) -> MediaSpec | None:
    return MediaSpec(kind=media[0].kind, url=media[0].url) if media else None


def _media_key(media: list[PostMedia]) -> list[tuple]:
    """По чему понятно, что медиа сменилось: вид и источник, а не file_id."""
    return [(item.kind, item.url, item.upload_id) for item in media]


def utcnow() -> datetime:
    return datetime.now(UTC)


def validate_publish_at(publish_at: datetime | None) -> datetime | None:
    if publish_at is None:
        return None
    if publish_at.tzinfo is None:
        raise InvalidInputError(
            "publish_at has no timezone offset",
            hint="Pass time in ISO 8601 with offset, e.g. 2026-12-05T09:00:00+05:00. "
            "list_channels returns the user's timezone and current time.",
        )
    if publish_at <= utcnow():
        raise InvalidInputError(
            "publish_at is in the past",
            hint="Check the current time in list_channels and pass a future time, or use publish_draft.",
        )
    return publish_at.astimezone(UTC)


class PostService:
    def __init__(self, db: AsyncSession, tg: TelegramGateway, preview: PreviewService | None = None):
        """preview=None — без превью в личке (тесты логики статусов)."""
        self.db = db
        self.tg = tg
        self.preview = preview
        self.repo = PostRepository(db=db)
        self.event_repo = PostEventRepository(db=db)
        self.user_repo = UserRepository(db=db)
        self.profile_repo = ChannelProfileRepository(db=db)
        self.uploads = MediaUploadService(db=db)
        self.policy = ChannelPolicy(db=db, tg=tg)
        self.quota = QuotaService(db=db)

    # ─── Черновики ────────────────────────────────────────────────────────────

    async def create_draft(self, user_id: int, payload: DraftCreateIn) -> PostWithWarningsOut:
        user = await self._get_user(user_id)
        channel = await self.policy.get_channel(user_id=user.id, channel_id=payload.channel_id)
        await self.policy.ensure_can_post(user, channel)
        await self.quota.check_create_draft(user)

        content = await self._content(user, payload.format, payload.text, payload.media, current=[])
        content.warnings += await self._format_hints(channel, payload.format, payload.text)
        publish_at = validate_publish_at(payload.publish_at)
        media_bytes = await self._fetch_media(content.media) if payload.format == F.text else None

        post = await self.repo.create(
            channel_id=channel.id,
            author_user_id=user.id,
            text=content.html,
            post_format=payload.format.value,
            media=content.media,
            publish_at=publish_at,
        )
        await self._log(post, user, E.created, revision=post.revision, format=post.format)
        await self.db.commit()
        warnings = content.warnings + await self._show_preview(post, channel, media_bytes)
        return PostWithWarningsOut(post=self._out(post, channel), warnings=warnings)

    async def update_draft(self, user_id: int, post_id: int, payload: DraftUpdateIn) -> PostWithWarningsOut:
        user, post, channel = await self._load_for_change(user_id, post_id)
        ensure_editable(post.status)
        await self.policy.ensure_can_post(user, channel)

        fields = payload.model_fields_set
        post_format = payload.format or F(post.format)
        format_changed = post_format.value != post.format
        if format_changed and payload.text is None:
            raise InvalidInputError(
                f"Changing the format to {post_format.value} needs the whole text in that format",
                hint="Pass text together with format: Telegram HTML for text, Rich HTML for rich.",
            )
        text = payload.text if payload.text is not None else post.text
        # Медиа rich-поста живёт в его HTML: при переходе в text оно не переносится
        current = [] if format_changed and post_format == F.text else list(post.media)
        content = await self._content(
            user, post_format, text, payload.media if payload.media_changed else None, current
        )
        if payload.text is not None:
            content.warnings += await self._format_hints(channel, post_format, payload.text)
        media_changed = _media_key(content.media) != _media_key(post.media)

        changes: dict[str, object] = {}
        media_bytes = None
        if content.html != post.text:
            changes["text"] = content.html
        if format_changed:
            changes["format"] = post_format.value
        if media_changed:
            # Новое медиа по URL проверяется до сохранения: битая ссылка — ошибка сразу
            if post_format == F.text:
                media_bytes = await self._fetch_media(content.media)
            changes["media"] = content.media
        if "publish_at" in fields:
            publish_at = validate_publish_at(payload.publish_at)
            if publish_at != post.publish_at:
                changes["publish_at"] = publish_at

        if not changes:
            return PostWithWarningsOut(
                post=self._out(post, channel), warnings=content.warnings + ["Nothing changed."]
            )

        for name, value in changes.items():
            if name == "media":
                await self.repo.replace_media(post, value)
            else:
                setattr(post, name, value)
        # Новая ревизия: старое подтверждение и кнопки старого превью недействительны
        post.revision += 1
        self._reset_approval(post)

        target = {
            S.draft: S.draft,
            S.failed: S.draft,
            S.awaiting_approval: S.awaiting_approval,
            S.scheduled: S.awaiting_approval if user.require_approval else S.scheduled,
        }[S(post.status)]
        if target == S.scheduled:
            self._mark_approved(post, user)
            # В очереди без времени пост не уйдёт никогда: «без времени» значит «сейчас»
            post.publish_at = post.publish_at or utcnow()
        if post.status == S.failed.value:
            post.error = None
        await self._move(post, user, target, E.updated, revision=post.revision, fields=sorted(changes))
        await self.db.commit()
        warnings = content.warnings + await self._show_preview(
            post, channel, media_bytes, media_changed=media_changed
        )
        return PostWithWarningsOut(post=self._out(post, channel), warnings=warnings)

    # ─── Публикация и расписание ──────────────────────────────────────────────

    async def publish_draft(self, user_id: int, post_id: int) -> PostWithWarningsOut:
        """Опубликовать как можно скорее (после подтверждения, если оно нужно)."""
        return await self._request_publication(user_id, post_id, publish_at=None)

    async def schedule_draft(self, user_id: int, post_id: int, publish_at: datetime) -> PostWithWarningsOut:
        if publish_at is None:
            raise InvalidInputError("publish_at is required", hint="Use publish_draft to publish right away.")
        return await self._request_publication(user_id, post_id, publish_at=validate_publish_at(publish_at))

    async def approve(self, user_id: int, post_id: int, revision: int, publish_now: bool) -> PostOut:
        """
        Кнопка превью: «Опубликовать» (publish_now) или «Подтвердить на время».
        Кнопка старой ревизии не срабатывает.
        """
        user, post, channel = await self._load_for_change(user_id, post_id)
        if post.status == S.scheduled.value and post.approved_revision == post.revision:
            raise ConflictError("Post is already approved and scheduled")
        ensure_editable(post.status)
        if revision != post.revision:
            raise StalePreviewError(
                "This preview is outdated: the post was edited after it was sent",
                hint="Use the buttons under the latest preview.",
            )
        await self.policy.ensure_can_post(user, channel)
        await self.quota.check_publish(user)

        if publish_now or post.publish_at is None or post.publish_at <= utcnow():
            post.publish_at = utcnow()
        self._mark_approved(post, user)
        post.error = None
        await self._log(post, user, E.approved, revision=post.revision)
        await self._move(post, user, S.scheduled, E.scheduled, publish_at=post.publish_at.isoformat())
        await self.db.commit()
        await self._show_preview(post, channel)
        return self._out(post, channel)

    async def cancel(self, user_id: int, post_id: int) -> PostOut:
        user, post, channel = await self._load_for_change(user_id, post_id)
        ensure_editable(post.status)
        await self._move(post, user, S.cancelled, E.cancelled)
        await self.db.commit()
        await self._show_preview(post, channel)
        return self._out(post, channel)

    # ─── Опубликованный пост ──────────────────────────────────────────────────

    async def edit_published_post(self, user_id: int, post_id: int, text: str) -> PostWithWarningsOut:
        """
        Исправить текст опубликованного поста прямо в канале (editMessageText или
        editMessageCaption — по виду сообщения). Статус не меняется, ревизия растёт.

        Вид сообщения в Telegram сменить нельзя: пост-фото не станет текстом с
        превью картинки и наоборот — такая правка отклоняется. Медиа text-поста не
        меняется; у rich-поста медиа — часть HTML и меняется вместе с ним.
        """
        user, post, channel = await self._load_for_change(user_id, post_id)
        if post.status != S.published.value or post.telegram_message_id is None:
            raise ConflictError(
                f"Post is {post.status}, only published posts can be edited in the channel",
                hint="Use update_draft for drafts and scheduled posts.",
            )
        await self.policy.ensure_can_edit(user, channel)

        post_format = F(post.format)
        current = render_post(post.text, post.media, post.format)
        try:
            content = await self._content(user, post_format, text, None, list(post.media))
        except InvalidInputError as exc:
            if current.mode in {RenderModeEnum.photo, RenderModeEnum.video}:
                # Слишком длинная подпись: подсказка про вид поста понятнее общей
                raise InvalidInputError(exc.message, hint=_MODE_CHANGE_HINT[current.mode]) from exc
            raise
        media_changed = _media_key(content.media) != _media_key(post.media)
        if content.html == post.text and not media_changed:
            return PostWithWarningsOut(post=self._out(post, channel), warnings=["Nothing changed."])

        rendered = render_post(content.html, content.media, post.format)
        if rendered.mode != current.mode:
            raise InvalidInputError(
                "This edit would change the message type, Telegram can't do that for a published post",
                hint=_MODE_CHANGE_HINT[current.mode],
            )

        try:
            sent = await self.tg.edit_rendered(
                channel.telegram_chat_id, post.telegram_message_id, rendered, keep_media=True
            )
        except ReplaceNeededError as exc:
            raise ConflictError(
                f"Telegram refused to edit the message: {exc}",
                hint="The message may have been deleted from the channel. Check it with get_recent_posts.",
            ) from exc
        except DeliveryError as exc:
            raise ConflictError(
                f"Telegram refused to edit the message: {exc}", hint="Try again in a minute."
            ) from exc

        post.text = content.html
        if media_changed:
            await self.repo.replace_media(post, content.media)
        remember_file_ids(post, sent)
        post.revision += 1
        post.error = None
        await self._log(post, user, E.edited, revision=post.revision)
        await self.db.commit()
        warnings = content.warnings + await self._show_preview(post, channel)
        return PostWithWarningsOut(post=self._out(post, channel), warnings=warnings)

    # ─── Чтение ───────────────────────────────────────────────────────────────

    async def list_posts(
        self,
        user_id: int,
        channel_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[PostOut]:
        await self._get_user(user_id)
        if channel_id is not None:
            await self.policy.get_channel(user_id=user_id, channel_id=channel_id)
        if status is not None and status not in {item.value for item in S}:
            raise InvalidInputError(
                f"Unknown status {status!r}", hint="Statuses: " + ", ".join(item.value for item in S)
            )
        rows = await self.repo.list_for_member(
            user_id=user_id, channel_id=channel_id, status=status, limit=min(max(limit, 1), 100)
        )
        return [self._out(post, channel) for post, channel in rows]

    async def get_recent_posts(self, user_id: int, channel_id: int, limit: int = 10) -> list[RecentPostOut]:
        await self._get_user(user_id)
        channel = await self.policy.get_channel(user_id=user_id, channel_id=channel_id)
        posts = await self.repo.list_recent_published(
            channel_id=channel.id, limit=min(max(limit, 1), RECENT_POSTS_LIMIT)
        )
        return [
            RecentPostOut(
                text=post.text,
                format=post.format,
                source=post.source,
                published_at=post.published_at,
                link=post_link(channel, post.telegram_message_id),
            )
            for post in posts
        ]

    async def status_hint(self, user_id: int, post_id: int) -> str:
        """Короткий статус поста для кнопки превью «ℹ️»."""
        user = await self._get_user(user_id)
        post = await self.repo.get(post_id)
        if post is None:
            raise NotFoundError("Post not found", hint=POST_NOT_FOUND_HINT)
        try:
            await self.policy.get_channel(user_id=user.id, channel_id=post.channel_id)
        except NotFoundError:
            raise NotFoundError("Post not found", hint=POST_NOT_FOUND_HINT) from None
        return status_text(post, user.timezone)

    # ─── Внутреннее ───────────────────────────────────────────────────────────

    async def _request_publication(
        self, user_id: int, post_id: int, publish_at: datetime | None
    ) -> PostWithWarningsOut:
        user, post, channel = await self._load_for_change(user_id, post_id)
        ensure_editable(post.status)
        await self.policy.ensure_can_post(user, channel)
        await self.quota.check_publish(user)

        post.publish_at = publish_at
        post.error = None
        approved = post.approved_revision == post.revision
        if approved or not user.require_approval:
            if not approved:
                self._mark_approved(post, user)
                await self._log(post, user, E.approved, revision=post.revision, auto=True)
            post.publish_at = publish_at or utcnow()
            await self._move(post, user, S.scheduled, E.scheduled, publish_at=post.publish_at.isoformat())
        else:
            # publish_at = None — опубликовать сразу после нажатия кнопки
            await self._move(
                post,
                user,
                S.awaiting_approval,
                E.approval_requested,
                publish_at=publish_at.isoformat() if publish_at else None,
            )
        await self.db.commit()
        warnings = await self._show_preview(post, channel)
        return PostWithWarningsOut(post=self._out(post, channel), warnings=warnings)

    async def _content(
        self,
        user: User,
        post_format: F,
        text: str,
        media_in: list[MediaIn] | None,
        current: list[PostMedia],
    ) -> "_Content":
        """
        Текст и медиа поста в своём формате, проверенные до сохранения.

        - text: Telegram HTML + не больше одного медиа из media_in; media_in=None —
          остаётся current.
        - rich: Rich HTML, медиа — <img>/<video> из самого HTML; file_id уже
          отправленных файлов берутся из current.
        """
        if post_format == F.rich:
            if media_in:
                raise InvalidInputError(
                    "The media parameter is not used for rich posts",
                    hint='Put photos and videos into the HTML: <img src="..."/>, <video src="..."></video>; '
                    "src is a direct https link or upload:N.",
                )
            rich = sanitize_rich_html(text)
            media = await self._rich_media(user, rich.media, reuse=current)
            return _Content(html=rich.html, media=media, warnings=rich.warnings)

        media = current
        if media_in is not None:
            resolved = await self._resolve_media(user, media_in)
            if _media_key(resolved) != _media_key(current):
                media = resolved
        formatted = validate_post_content(text, _media_spec(media))
        return _Content(html=formatted.html, media=media, warnings=formatted.warnings)

    async def _format_hints(self, channel: Channel, post_format: F, text: str) -> list[str]:
        """Подсказка ИИ про text/rich: по предпочтению канала и по виду самого поста."""
        profile = await self.profile_repo.get_by_channel(channel.id)
        preferred = FormatPreferenceEnum(profile.preferred_format) if profile else FormatPreferenceEnum.auto
        return format_hints(post_format, preferred, text)

    async def _rich_media(
        self, user: User, refs: list[RichMediaRef], reuse: list[PostMedia]
    ) -> list[PostMedia]:
        """<img>/<video> rich-поста → PostMedia по порядку; уже загруженные файлы — по file_id."""
        known = {(item.kind, item.url, item.upload_id): item.file_id for item in reuse if item.file_id}
        media = []
        for position, ref in enumerate(refs):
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
            media.append(
                PostMedia(
                    position=position, kind=ref.kind, url=ref.url, upload_id=ref.upload_id, file_id=file_id
                )
            )
        return media

    async def _resolve_media(self, user: User, items: list[MediaIn]) -> list[PostMedia]:
        """MediaIn → несохранённые PostMedia. Загрузка — только своя."""
        media = []
        for position, item in enumerate(items):
            if item.upload_id is None:
                media.append(PostMedia(position=position, kind=item.type.value, url=item.url))
                continue
            upload = await self.uploads.get(user.id, item.upload_id)
            if item.type is not None and item.type.value != upload.kind:
                raise InvalidInputError(
                    f"Upload {upload.id} is a {upload.kind}, not a {item.type.value}",
                    hint="Omit type for uploads, it is taken from the upload.",
                )
            media.append(
                PostMedia(position=position, kind=upload.kind, upload_id=upload.id, file_id=upload.file_id)
            )
        return media

    async def _fetch_media(self, media: list[PostMedia]) -> bytes | None:
        """Медиа по URL скачивается до сохранения: битая ссылка — ошибка ИИ сразу."""
        if not media or media[0].file_id or self.preview is None:
            return None
        return await self.preview.fetch_media(media[0].kind, media[0].url)

    async def _show_preview(
        self,
        post: Post,
        channel: Channel,
        media_bytes: bytes | None = None,
        media_changed: bool = False,
    ) -> list[str]:
        """После commit: превью — не часть транзакции, его сбой не откатывает пост."""
        if self.preview is None:
            return []
        return await self.preview.show(post, channel, media_bytes, media_changed=media_changed)

    async def _get_user(self, user_id: int) -> User:
        user = await self.user_repo.get(user_id)
        return self.policy.ensure_user_allowed(user)

    async def _load_for_change(self, user_id: int, post_id: int) -> tuple[User, Post, Channel]:
        """Пост под блокировкой строки. Чужой пост неотличим от несуществующего."""
        user = await self._get_user(user_id)
        post = await self.repo.get(post_id, for_update=True)
        if post is None:
            raise NotFoundError("Post not found", hint=POST_NOT_FOUND_HINT)
        try:
            channel = await self.policy.get_channel(user_id=user.id, channel_id=post.channel_id)
        except NotFoundError:
            raise NotFoundError("Post not found", hint=POST_NOT_FOUND_HINT) from None
        if post.source != PostSourceEnum.service.value:
            raise ConflictError(
                "This post was published directly in the channel and can't be managed here",
                hint="Only posts created with create_draft can be changed.",
            )
        return user, post, channel

    @staticmethod
    def _mark_approved(post: Post, user: User) -> None:
        post.approved_revision = post.revision
        post.approved_at = utcnow()
        post.approved_by_user_id = user.id

    @staticmethod
    def _reset_approval(post: Post) -> None:
        post.approved_revision = None
        post.approved_at = None
        post.approved_by_user_id = None

    async def _move(self, post: Post, user: User, target: S, event: E, **payload) -> None:
        """Переход статуса + запись в журнал. Единственное место, где меняется status."""
        ensure_transition(post.status, target)
        previous = post.status
        post.status = target.value
        await self._log(post, user, event, **{"from": previous, "to": target.value, **payload})

    async def _log(self, post: Post, user: User | None, event: E, **payload) -> None:
        await self.event_repo.add(
            post_id=post.id, user_id=user.id if user else None, type=event.value, payload=payload or None
        )

    @staticmethod
    def _out(post: Post, channel: Channel) -> PostOut:
        return PostOut(
            id=post.id,
            channel_id=post.channel_id,
            channel_title=channel.title,
            source=post.source,
            status=post.status,
            text=post.text,
            format=post.format,
            media=[MediaOut(type=item.kind, url=item.url, upload_id=item.upload_id) for item in post.media],
            publish_at=post.publish_at,
            published_at=post.published_at,
            revision=post.revision,
            is_approved=post.approved_revision == post.revision,
            link=post_link(channel, post.telegram_message_id),
            error=post.error,
            created_at=post.created_at,
        )

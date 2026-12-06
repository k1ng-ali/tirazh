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

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, InvalidInputError, NotFoundError, StalePreviewError
from app.enums.post_event_type import PostEventTypeEnum as E
from app.enums.post_source import PostSourceEnum
from app.enums.post_status import PostStatusEnum as S
from app.models.channel import Channel
from app.models.post import Post
from app.models.user import User
from app.policy.channel_policy import ChannelPolicy
from app.policy.quota import QuotaService
from app.repositories.post_event_repo import PostEventRepository
from app.repositories.post_repo import PostRepository
from app.repositories.user_repo import UserRepository
from app.schemas.post import DraftCreateIn, DraftUpdateIn, PostOut, PostWithWarningsOut, RecentPostOut
from app.services.post_state import ensure_editable, ensure_transition
from app.services.preview_service import PreviewService
from app.telegram.formatting import CAPTION_LIMIT, validate_post_content
from app.telegram.gateway import DeliveryError, ReplaceNeededError, TelegramGateway
from app.telegram.links import post_link
from app.telegram.preview_keyboard import status_text
from app.telegram.renderer import RenderModeEnum, render_post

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
    RenderModeEnum.text: "Images can't be added to a published post. Create a new post with create_draft.",
}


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
        self.policy = ChannelPolicy(db=db, tg=tg)
        self.quota = QuotaService(db=db)

    # ─── Черновики ────────────────────────────────────────────────────────────

    async def create_draft(self, user_id: int, payload: DraftCreateIn) -> PostWithWarningsOut:
        user = await self._get_user(user_id)
        channel = await self.policy.get_channel(user_id=user.id, channel_id=payload.channel_id)
        await self.policy.ensure_can_post(user, channel)
        await self.quota.check_create_draft(user)

        formatted = validate_post_content(payload.text, payload.image_url)
        publish_at = validate_publish_at(payload.publish_at)
        image_bytes = await self._fetch_image(payload.image_url)

        post = await self.repo.create(
            channel_id=channel.id,
            author_user_id=user.id,
            text=formatted.html,
            image_url=payload.image_url,
            publish_at=publish_at,
        )
        await self._log(post, user, E.created, revision=post.revision)
        await self.db.commit()
        warnings = formatted.warnings + await self._show_preview(post, channel, image_bytes)
        return PostWithWarningsOut(post=self._out(post, channel), warnings=warnings)

    async def update_draft(self, user_id: int, post_id: int, payload: DraftUpdateIn) -> PostWithWarningsOut:
        user, post, channel = await self._load_for_change(user_id, post_id)
        ensure_editable(post.status)
        await self.policy.ensure_can_post(user, channel)

        fields = payload.model_fields_set
        text = payload.text if payload.text is not None else post.text
        image_url = payload.image_url if "image_url" in fields else post.image_url
        formatted = validate_post_content(text, image_url)

        changes: dict[str, object] = {}
        image_bytes = None
        if formatted.html != post.text:
            changes["text"] = formatted.html
        if image_url != post.image_url:
            # Новая картинка проверяется до сохранения: битая ссылка — ошибка сразу
            image_bytes = await self._fetch_image(image_url)
            changes["image_url"] = image_url
            changes["image_file_id"] = None
        if "publish_at" in fields:
            publish_at = validate_publish_at(payload.publish_at)
            if publish_at != post.publish_at:
                changes["publish_at"] = publish_at

        if not changes:
            return PostWithWarningsOut(
                post=self._out(post, channel), warnings=formatted.warnings + ["Nothing changed."]
            )

        for name, value in changes.items():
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
        warnings = formatted.warnings + await self._show_preview(post, channel, image_bytes)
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
        превью картинки и наоборот — такая правка отклоняется.
        """
        user, post, channel = await self._load_for_change(user_id, post_id)
        if post.status != S.published.value or post.telegram_message_id is None:
            raise ConflictError(
                f"Post is {post.status}, only published posts can be edited in the channel",
                hint="Use update_draft for drafts and scheduled posts.",
            )
        await self.policy.ensure_can_edit(user, channel)

        formatted = validate_post_content(text, post.image_url)
        if formatted.html == post.text:
            return PostWithWarningsOut(post=self._out(post, channel), warnings=["Nothing changed."])

        current = render_post(post.text, post.image_url, post.image_file_id)
        rendered = render_post(formatted.html, post.image_url, post.image_file_id)
        if rendered.mode != current.mode:
            raise InvalidInputError(
                "This edit would change the message type, Telegram can't do that for a published post",
                hint=_MODE_CHANGE_HINT[current.mode],
            )

        try:
            await self.tg.edit_rendered(channel.telegram_chat_id, post.telegram_message_id, rendered)
        except ReplaceNeededError as exc:
            raise ConflictError(
                f"Telegram refused to edit the message: {exc}",
                hint="The message may have been deleted from the channel. Check it with get_recent_posts.",
            ) from exc
        except DeliveryError as exc:
            raise ConflictError(
                f"Telegram refused to edit the message: {exc}", hint="Try again in a minute."
            ) from exc

        post.text = formatted.html
        post.revision += 1
        post.error = None
        await self._log(post, user, E.edited, revision=post.revision)
        await self.db.commit()
        warnings = formatted.warnings + await self._show_preview(post, channel)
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

    async def _fetch_image(self, image_url: str | None) -> bytes | None:
        if image_url is None or self.preview is None:
            return None
        return await self.preview.fetch_image(image_url)

    async def _show_preview(
        self, post: Post, channel: Channel, image_bytes: bytes | None = None
    ) -> list[str]:
        """После commit: превью — не часть транзакции, его сбой не откатывает пост."""
        if self.preview is None:
            return []
        return await self.preview.show(post, channel, image_bytes)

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
            image_url=post.image_url,
            publish_at=post.publish_at,
            published_at=post.published_at,
            revision=post.revision,
            is_approved=post.approved_revision == post.revision,
            link=post_link(channel, post.telegram_message_id),
            error=post.error,
            created_at=post.created_at,
        )

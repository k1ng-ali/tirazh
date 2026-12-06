"""
Публикация постов из очереди в канал (SPEC: «Планировщик»). Вызывает воркер.

1. claim_due: атомарно забирает подошедшие посты (scheduled → publishing),
   только с подтверждённой текущей ревизией. Пост не уйдёт дважды даже при двух
   воркерах: строки забираются через FOR UPDATE SKIP LOCKED.
2. publish: перед отправкой ещё раз проверяет права автора и бота, отправляет
   той же отрисовкой, что и превью (app.telegram.renderer), без кнопок.
   - 429 — ждёт retry_after и повторяет (суммарно не дольше RATE_LIMIT_BUDGET);
   - сеть / 5xx — до MAX_TRANSIENT_ATTEMPTS попыток с паузой;
   - постоянная ошибка (нет прав, чат не найден, плохой запрос) — сразу failed.
   Итог: published (+ кнопка-ссылка под превью) или failed (+ сообщение автору,
   под превью снова кнопки публикации).
3. recover_stuck: пост, застрявший в publishing (воркер упал посреди отправки),
   переводится в failed с просьбой проверить канал. Повторно вслепую не
   отправляется — иначе возможен дубль.

Ограничение: сетевая ошибка могла случиться уже после того, как Telegram принял
сообщение (обрыв при чтении ответа). Повтор в этом случае даст дубль — SPEC
допускает до 3 попыток, это осознанный компромисс.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError, NotFoundError
from app.enums.post_event_type import PostEventTypeEnum as E
from app.enums.post_status import PostStatusEnum as S
from app.models.channel import Channel
from app.models.media import PostMedia
from app.models.post import Post
from app.models.user import User
from app.policy.channel_policy import ChannelPolicy
from app.repositories.channel_repo import ChannelRepository
from app.repositories.post_event_repo import PostEventRepository
from app.repositories.post_repo import PostRepository
from app.repositories.user_repo import UserRepository
from app.services.post_state import ensure_transition
from app.services.preview_service import PreviewService
from app.telegram import texts
from app.telegram.gateway import (
    DeliveryError,
    RetryAfterError,
    SentMessage,
    TelegramGateway,
    TransientDeliveryError,
)
from app.telegram.links import post_link
from app.telegram.renderer import RenderedPost, render_post

logger = logging.getLogger(__name__)

CLAIM_BATCH = 10
# Сеть / 5xx: всего попыток и паузы между ними (секунды)
MAX_TRANSIENT_ATTEMPTS = 3
TRANSIENT_BACKOFF_SECONDS = (2.0, 5.0)
# 429: сколько суммарно готовы ждать retry_after. Должно быть заметно меньше
# STUCK_AFTER, иначе восстановление сочтёт живую публикацию зависшей.
RATE_LIMIT_BUDGET_SECONDS = 300.0
# Пост в publishing дольше этого — воркер упал посреди отправки
STUCK_AFTER = timedelta(minutes=10)

STUCK_ERROR = (
    "Publishing was interrupted: the post may or may not have been published. "
    "Check the channel before publishing it again."
)


class PublishError(Exception):
    """Публикация не удалась окончательно; message уходит в posts.error."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def utcnow() -> datetime:
    return datetime.now(UTC)


class PublisherService:
    def __init__(
        self,
        db: AsyncSession,
        tg: TelegramGateway,
        preview: PreviewService,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        """sleep подменяется в тестах, чтобы не ждать паузы на самом деле."""
        self.db = db
        self.tg = tg
        self.preview = preview
        self.sleep = sleep
        self.repo = PostRepository(db=db)
        self.event_repo = PostEventRepository(db=db)
        self.user_repo = UserRepository(db=db)
        self.channel_repo = ChannelRepository(db=db)
        self.policy = ChannelPolicy(db=db, tg=tg)

    # ─── Очередь ──────────────────────────────────────────────────────────────

    async def claim_due(self, limit: int = CLAIM_BATCH) -> list[int]:
        """Забрать подошедшие посты (scheduled → publishing). Возвращает их id."""
        ensure_transition(S.scheduled.value, S.publishing)
        post_ids = await self.repo.claim_due(now=utcnow(), limit=limit)
        for post_id in post_ids:
            await self.event_repo.add(
                post_id=post_id,
                user_id=None,
                type=E.publishing.value,
                payload={"from": S.scheduled.value, "to": S.publishing.value},
            )
        await self.db.commit()
        return post_ids

    async def publish(self, post_id: int) -> str | None:
        """Опубликовать забранный пост. Возвращает итоговый статус (None — пост не в publishing)."""
        post = await self.repo.get(post_id)
        if post is None or post.status != S.publishing.value:
            logger.warning("Post %s is not publishing, skipped", post_id)
            return None
        channel = await self.channel_repo.get(post.channel_id)
        author = await self.user_repo.get(post.author_user_id) if post.author_user_id else None

        try:
            sent = await self._deliver(post, channel, author)
        except PublishError as exc:
            logger.info("Post %s failed: %s", post.id, exc.message)
            await self._fail(post, channel, author, exc.message)
            return post.status

        await self._succeed(post, channel, author, sent)
        return post.status

    async def recover_stuck(self, older_than: timedelta = STUCK_AFTER) -> list[int]:
        """Застрявшие в publishing → failed без повторной отправки."""
        posts = await self.repo.list_stuck_publishing(before=utcnow() - older_than)
        for post in posts:
            post.error = STUCK_ERROR
            await self._move(post, S.failed, E.failed, error=STUCK_ERROR, recovered=True)
        await self.db.commit()

        for post in posts:
            logger.warning("Post %s was stuck in publishing, marked failed", post.id)
            channel = await self.channel_repo.get(post.channel_id)
            author = await self.user_repo.get(post.author_user_id) if post.author_user_id else None
            await self._report(post, channel, author, texts.post_publish_interrupted(channel.title, post.id))
        return [post.id for post in posts]

    # ─── Отправка ─────────────────────────────────────────────────────────────

    async def _deliver(self, post: Post, channel: Channel, author: User | None) -> SentMessage:
        if author is None:
            raise PublishError("The post has no author anymore, it can't be published")
        if post.approved_revision != post.revision:
            # claim_due это уже проверил; защита на случай ручной правки БД
            raise PublishError("The current revision of the post is not approved")

        media = post.media[0] if post.media else None
        rendered = render_post(post.text, media)
        media_bytes = await self._media_bytes(media, rendered)

        transient_failures = 0
        rate_limit_waited = 0.0
        while True:
            try:
                await self._ensure_rights(author, channel)
                return await self.tg.send_rendered(channel.telegram_chat_id, rendered, None, media_bytes)
            except RetryAfterError as exc:
                if rate_limit_waited + exc.retry_after > RATE_LIMIT_BUDGET_SECONDS:
                    raise PublishError(f"Telegram rate limit, gave up after waiting: {exc}") from exc
                logger.info("Post %s: 429, waiting %s s", post.id, exc.retry_after)
                rate_limit_waited += exc.retry_after
                await self.sleep(exc.retry_after)
            except TransientDeliveryError as exc:
                transient_failures += 1
                if transient_failures >= MAX_TRANSIENT_ATTEMPTS:
                    raise PublishError(
                        f"Telegram is unavailable ({MAX_TRANSIENT_ATTEMPTS} attempts): {exc}"
                    ) from exc
                pause = TRANSIENT_BACKOFF_SECONDS[
                    min(transient_failures - 1, len(TRANSIENT_BACKOFF_SECONDS) - 1)
                ]
                logger.info("Post %s: transient error, retry in %s s: %s", post.id, pause, exc)
                await self.sleep(pause)
            except DeliveryError as exc:
                raise PublishError(f"Telegram rejected the post: {exc}") from exc

    async def _ensure_rights(self, author: User, channel: Channel) -> None:
        """Права автора и бота — живая проверка (с кэшем), как перед любым действием с каналом."""
        try:
            self.policy.ensure_user_allowed(author)
            await self.policy.get_channel(user_id=author.id, channel_id=channel.id)
            await self.policy.ensure_can_post(author, channel)
        except NotFoundError as exc:
            # Policy прячет чужой канал за «не найдено»; здесь канал известен — говорим прямо
            raise PublishError(f"The author is no longer an admin of channel «{channel.title}»") from exc
        except DomainError as exc:
            raise PublishError(exc.message + (f". {exc.hint}" if exc.hint else "")) from exc

    async def _media_bytes(self, media: PostMedia | None, rendered: RenderedPost) -> bytes | None:
        """Фото или видео без file_id (превью не дошло) — скачиваем сами, как при превью."""
        if not rendered.has_media_file or rendered.file_id:
            return None
        try:
            return await self.preview.fetch_media(media.kind, media.url)
        except DomainError as exc:
            raise PublishError(exc.message) from exc

    # ─── Итог ─────────────────────────────────────────────────────────────────

    async def _succeed(self, post: Post, channel: Channel, author: User | None, sent: SentMessage) -> None:
        await self.repo.delete_channel_copy(channel_id=channel.id, telegram_message_id=sent.message_id)
        post.telegram_message_id = sent.message_id
        post.published_at = utcnow()
        post.error = None
        media = post.media[0] if post.media else None
        if sent.file_id and media is not None and not media.file_id:
            media.file_id = sent.file_id
        await self._move(post, S.published, E.published, telegram_message_id=sent.message_id)
        await self.db.commit()
        logger.info("Post %s published as message %s", post.id, sent.message_id)

        warnings = await self.preview.show(post, channel)
        if author is not None and (warnings or post.preview_message_id is None):
            # Кнопку-ссылку под превью показать не удалось — пришлём ссылку сообщением
            link = post_link(channel, post.telegram_message_id)
            await self.tg.notify(author.telegram_user_id, texts.post_published(channel.title, post.id, link))

    async def _fail(self, post: Post, channel: Channel, author: User | None, error: str) -> None:
        post.error = error
        await self._move(post, S.failed, E.failed, error=error)
        await self.db.commit()
        await self._report(post, channel, author, texts.post_publish_failed(channel.title, post.id, error))

    async def _report(self, post: Post, channel: Channel, author: User | None, text: str) -> None:
        """После commit: обновить превью (вернутся кнопки) и написать автору."""
        await self.preview.show(post, channel)
        if author is not None:
            await self.tg.notify(author.telegram_user_id, text)

    async def _move(self, post: Post, target: S, event: E, **payload) -> None:
        """Переход статуса + запись в журнал (действует воркер, user_id пустой)."""
        ensure_transition(post.status, target)
        previous = post.status
        post.status = target.value
        await self.event_repo.add(
            post_id=post.id,
            user_id=None,
            type=event.value,
            payload={"from": previous, "to": target.value, **payload},
        )

"""
Планировщик на живой БД (Telegram замокан): публикация, пропуск неподтверждённых,
429, постоянные ошибки, зависшие посты, параллельные воркеры, правка опубликованного.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.errors import ConflictError, InvalidInputError, PermissionDeniedError
from app.models import Post, PostEvent, PostMedia
from app.policy.rights_cache import rights_cache
from app.repositories.post_repo import PostRepository
from app.services.post_service import PostService
from app.services.preview_service import PreviewService
from app.services.publisher_service import STUCK_ERROR, PublisherService
from app.telegram.gateway import DeliveryError, MemberRights, RetryAfterError, SentMessage
from app.telegram.renderer import RenderModeEnum
from app.worker.scheduler import run_once
from tests.db.test_post_service import BOT_ID, CHAT_ID, OWNER_TG, link, setup_env  # noqa: F401
from tests.db.test_preview import IMAGE, FakeImages, PreviewTelegram, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

LINK_TEXT = "✅ Опубликован — открыть"


@pytest.fixture
def tg() -> PreviewTelegram:
    return PreviewTelegram()


@pytest.fixture
def images() -> FakeImages:
    return FakeImages()


@pytest.fixture
def sleep() -> AsyncMock:
    return AsyncMock()


@pytest_asyncio.fixture
async def env(db, tg, images, sleep):
    """(user, channel, post_service, publisher)"""
    user, channel = await link(db, tg)
    tg.notify.reset_mock()  # «канал подключён»
    preview = PreviewService(db=db, tg=tg, fetcher=images)
    posts = PostService(db=db, tg=tg, preview=preview)
    publisher = PublisherService(db=db, tg=tg, preview=preview, sleep=sleep)
    return user, channel, posts, publisher


async def approved_now(posts, user, channel, **kwargs) -> int:
    """Пост, подтверждённый кнопкой «Опубликовать сейчас»."""
    post = (await create(posts, user, channel, **kwargs)).post
    await posts.approve(user.id, post.id, revision=post.revision, publish_now=True)
    return post.id


async def reload(db, post_id: int) -> Post:
    return await PostRepository(db=db).get(post_id)


def channel_sends(tg) -> list:
    return [call for call in tg.send_rendered.await_args_list if call.args[0] == CHAT_ID]


def buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


async def event_types(db, post_id: int) -> list[str]:
    rows = await db.execute(select(PostEvent.type).where(PostEvent.post_id == post_id).order_by(PostEvent.id))
    return list(rows.scalars().all())


# ─── Публикация ───────────────────────────────────────────────────────────────


async def test_due_post_published_and_preview_shows_link(env, db, tg):
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel)

    assert await publisher.claim_due() == [post_id]
    assert await publisher.publish(post_id) == "published"

    [send] = channel_sends(tg)
    rendered, markup = send.args[1], send.args[2]
    assert rendered.mode == RenderModeEnum.text and markup is None
    post = await reload(db, post_id)
    assert post.status == "published"
    assert post.telegram_message_id == 102
    assert post.published_at is not None and post.error is None
    assert await event_types(db, post_id) == ["created", "approved", "scheduled", "publishing", "published"]

    # Превью в личке обновлено: кнопка-ссылка на пост
    preview_edit = tg.edit_rendered.await_args
    assert preview_edit.args[0] == OWNER_TG
    link_button = buttons(preview_edit.args[3])[-1]
    assert link_button.text == LINK_TEXT
    assert link_button.url == "https://t.me/chan/102"
    tg.notify.assert_not_awaited()


async def test_not_approved_and_future_posts_are_not_claimed(env, db, tg):
    user, channel, posts, publisher = env
    future = await approved_now(posts, user, channel)
    stale = await approved_now(posts, user, channel)
    past = datetime.now(UTC) - timedelta(minutes=1)
    await db.execute(
        update(Post).where(Post.id == future).values(publish_at=datetime.now(UTC) + timedelta(hours=1))
    )
    # Ревизия выросла, а подтверждение осталось старым
    await db.execute(update(Post).where(Post.id == stale).values(publish_at=past, revision=Post.revision + 1))
    await db.commit()

    assert await publisher.claim_due() == []
    assert (await reload(db, stale)).status == "scheduled"
    assert channel_sends(tg) == []


async def test_rate_limit_waits_and_retries(env, db, tg, sleep):
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel)
    tg.send_rendered.side_effect = [RetryAfterError("Too Many Requests", retry_after=3), SentMessage(500)]

    await publisher.claim_due()
    assert await publisher.publish(post_id) == "published"

    sleep.assert_awaited_once_with(3)
    assert (await reload(db, post_id)).telegram_message_id == 500


async def test_permanent_error_fails_and_notifies_author(env, db, tg):
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel)
    tg.send_rendered.side_effect = DeliveryError("Bad Request: chat not found")

    await publisher.claim_due()
    assert await publisher.publish(post_id) == "failed"

    post = await reload(db, post_id)
    assert "chat not found" in post.error
    assert await event_types(db, post_id) == ["created", "approved", "scheduled", "publishing", "failed"]
    chat_id, text = tg.notify.await_args.args
    assert chat_id == OWNER_TG and "Не удалось опубликовать" in text
    # Под превью снова кнопки публикации
    data = [button.callback_data for button in buttons(tg.edit_rendered.await_args.args[3])]
    assert f"pv:now:{post_id}:1" in data

    # Автор может опубликовать снова той же кнопкой
    tg.send_rendered.side_effect = tg._send
    await posts.approve(user.id, post_id, revision=1, publish_now=True)
    await publisher.claim_due()
    assert await publisher.publish(post_id) == "published"


async def test_lost_bot_rights_fail_without_sending(env, db, tg):
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel)
    tg.rights[BOT_ID] = MemberRights(status="administrator", is_admin=True, can_post=False, can_edit=False)
    rights_cache.clear()

    await publisher.claim_due()
    assert await publisher.publish(post_id) == "failed"

    assert channel_sends(tg) == []
    assert "can't post" in (await reload(db, post_id)).error
    tg.notify.assert_awaited_once()


async def test_photo_without_file_id_is_downloaded(env, db, tg, images):
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel, image_url=IMAGE)
    await db.execute(update(PostMedia).where(PostMedia.post_id == post_id).values(file_id=None))
    await db.commit()
    images.fetch.reset_mock()

    await publisher.claim_due()
    assert await publisher.publish(post_id) == "published"

    images.fetch.assert_awaited_once_with("photo", IMAGE)
    [send] = channel_sends(tg)
    assert send.args[1].mode == RenderModeEnum.photo and send.args[3] == b"png-bytes"
    assert (await reload(db, post_id)).media[0].file_id == "file-xyz"


# ─── Зависшие и параллельные воркеры ──────────────────────────────────────────


async def test_stuck_publishing_marked_failed_without_resend(env, db, tg):
    user, channel, posts, publisher = env
    stuck = await approved_now(posts, user, channel)
    fresh = await approved_now(posts, user, channel)
    await publisher.claim_due()
    await db.execute(
        update(Post).where(Post.id == stuck).values(updated_at=datetime.now(UTC) - timedelta(minutes=30))
    )
    await db.commit()

    assert await publisher.recover_stuck() == [stuck]

    post = await reload(db, stuck)
    assert post.status == "failed" and post.error == STUCK_ERROR
    assert (await reload(db, fresh)).status == "publishing"
    assert channel_sends(tg) == []
    assert "мог выйти" in tg.notify.await_args.args[1]


async def test_concurrent_claims_never_overlap(env, db, migrated_db_url):
    user, channel, posts, _ = env
    post_ids = [await approved_now(posts, user, channel) for _ in range(6)]

    engines = [create_async_engine(migrated_db_url) for _ in range(2)]
    try:

        async def claim(engine) -> list[int]:
            factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            async with factory() as session:
                claimed = await PostRepository(db=session).claim_due(now=datetime.now(UTC), limit=4)
                await asyncio.sleep(0.2)  # держим блокировки, пока второй воркер ищет посты
                await session.commit()
                return claimed

        first, second = await asyncio.gather(*(claim(engine) for engine in engines))
    finally:
        for engine in engines:
            await engine.dispose()

    assert not set(first) & set(second)
    assert sorted(first + second) == post_ids


async def test_worker_run_once_publishes(env, db, tg, migrated_db_url):
    user, channel, posts, _ = env
    post_id = await approved_now(posts, user, channel)

    engine = create_async_engine(migrated_db_url)
    try:
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        assert await run_once(factory, tg) == [post_id]
        assert await run_once(factory, tg) == []
    finally:
        await engine.dispose()

    assert (await reload(db, post_id)).status == "published"
    assert len(channel_sends(tg)) == 1


# ─── Правка опубликованного поста ─────────────────────────────────────────────


async def published(env, **kwargs) -> int:
    user, channel, posts, publisher = env
    post_id = await approved_now(posts, user, channel, **kwargs)
    await publisher.claim_due()
    await publisher.publish(post_id)
    return post_id


async def test_edit_published_post_edits_channel_message(env, db, tg):
    user, channel, posts, _ = env
    post_id = await published(env)
    message_id = (await reload(db, post_id)).telegram_message_id

    result = await posts.edit_published_post(user.id, post_id, "<b>Fixed</b>")

    assert result.post.status == "published" and result.post.revision == 2
    channel_edit = next(c for c in tg.edit_rendered.await_args_list if c.args[0] == CHAT_ID)
    assert channel_edit.args[1] == message_id
    assert channel_edit.args[2].html == "<b>Fixed</b>"
    assert len(channel_edit.args) == 3  # без кнопок
    assert channel_edit.kwargs == {"keep_media": True}
    assert (await event_types(db, post_id))[-1] == "edited"
    # Превью обновлено, кнопка-ссылка осталась
    assert buttons(tg.edit_rendered.await_args.args[3])[-1].text == LINK_TEXT


async def test_edit_published_photo_caption_too_long_rejected(env, db, tg):
    user, channel, posts, _ = env
    post_id = await published(env, image_url=IMAGE)

    with pytest.raises(InvalidInputError) as info:
        await posts.edit_published_post(user.id, post_id, "x" * 1500)
    assert "1024" in info.value.hint
    assert not [c for c in tg.edit_rendered.await_args_list if c.args[0] == CHAT_ID]


async def test_edit_published_requires_published_and_bot_can_edit(env, db, tg):
    user, channel, posts, _ = env
    draft = (await create(posts, user, channel)).post
    with pytest.raises(ConflictError):
        await posts.edit_published_post(user.id, draft.id, "<b>x</b>")

    post_id = await published(env)
    tg.rights[BOT_ID] = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=False)
    rights_cache.clear()
    with pytest.raises(PermissionDeniedError):
        await posts.edit_published_post(user.id, post_id, "<b>x</b>")

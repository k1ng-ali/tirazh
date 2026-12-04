"""
Сервис постов на живой БД (Telegram замокан): статусная машина, подтверждение
по ревизии, проверка прав, лимиты, журнал событий.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
    StalePreviewError,
)
from app.models import Channel, ChannelMember, Post, PostEvent, User
from app.policy.rights_cache import rights_cache
from app.schemas.channel import ChannelProfileIn
from app.schemas.post import DraftCreateIn, DraftUpdateIn
from app.schemas.telegram import TelegramUserIn
from app.services.channel_post_service import ChannelPostService
from app.services.channel_service import ChannelService
from app.services.post_service import PostService
from app.telegram.gateway import MemberRights

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

OWNER_TG = 1001
OTHER_TG = 3003
BOT_ID = 999
CHAT_ID = -1001234567890

ADMIN = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=True)
CREATOR = MemberRights(status="creator", is_admin=True, can_post=True, can_edit=True)
NOBODY = MemberRights.none()


class FakeTelegram:
    """Права в канале по Telegram ID; меняются прямо в тесте."""

    def __init__(self):
        self.bot_id = BOT_ID
        self.rights = {BOT_ID: ADMIN, OWNER_TG: CREATOR, OTHER_TG: CREATOR}
        self.get_member_rights = AsyncMock(side_effect=self._rights)
        self.notify = AsyncMock(return_value=True)
        self.leave_chat = AsyncMock()

    async def _rights(self, chat_id: int, user_id: int) -> MemberRights:
        return self.rights.get(user_id, NOBODY)


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    monkeypatch.setattr(settings, "ALLOWED_TELEGRAM_IDS", f"{OWNER_TG},{OTHER_TG}")
    rights_cache.clear()
    yield
    rights_cache.clear()


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


async def link(db, tg, actor_tg: int = OWNER_TG, chat_id: int = CHAT_ID, username: str | None = "chan"):
    await ChannelService(db=db, tg=tg).handle_bot_membership(
        telegram_chat_id=chat_id,
        title=f"Channel {chat_id}",
        username=username,
        bot_rights=ADMIN,
        actor=TelegramUserIn(telegram_user_id=actor_tg),
    )
    user = (await db.execute(select(User).where(User.telegram_user_id == actor_tg))).scalar_one()
    channel = (await db.execute(select(Channel).where(Channel.telegram_chat_id == chat_id))).scalar_one()
    return user, channel


@pytest_asyncio.fixture
async def owner(db, tg):
    """(user, channel, service) — владелец с привязанным каналом."""
    user, channel = await link(db, tg)
    return user, channel, PostService(db=db, tg=tg)


async def create(service, user, channel, text="<b>Hello</b>", **kwargs):
    result = await service.create_draft(user.id, DraftCreateIn(channel_id=channel.id, text=text, **kwargs))
    return result.post


def future(hours: int = 3) -> datetime:
    return datetime.now(UTC) + timedelta(hours=hours)


async def set_require_approval(db, user, value: bool) -> None:
    user.require_approval = value
    await db.commit()


# ─── Черновик ─────────────────────────────────────────────────────────────────


async def test_create_draft(owner, db):
    user, channel, service = owner
    result = await service.create_draft(
        user.id, DraftCreateIn(channel_id=channel.id, text="<p>Hi</p> <b>there</b>")
    )

    assert result.post.status == "draft"
    assert result.post.revision == 1
    assert result.post.is_approved is False
    assert result.post.text == "Hi\n <b>there</b>"
    assert result.warnings
    events = (await db.execute(select(PostEvent.type))).scalars().all()
    assert events == ["created"]


async def test_create_draft_rejects_broken_markup_and_long_text(owner):
    user, channel, service = owner
    with pytest.raises(InvalidInputError):
        await create(service, user, channel, text="<b>oops")
    with pytest.raises(InvalidInputError):
        await create(service, user, channel, text="a" * 5000)


async def test_create_draft_in_foreign_channel_not_found(db, tg):
    _, foreign_channel = await link(db, tg, actor_tg=OTHER_TG, chat_id=-100777)
    user, _ = await link(db, tg)
    with pytest.raises(NotFoundError):
        await PostService(db=db, tg=tg).create_draft(
            user.id, DraftCreateIn(channel_id=foreign_channel.id, text="x")
        )


async def test_create_draft_past_or_naive_time(owner):
    user, channel, service = owner
    with pytest.raises(InvalidInputError, match="past"):
        await create(service, user, channel, publish_at=datetime.now(UTC) - timedelta(minutes=1))
    with pytest.raises(InvalidInputError, match="offset"):
        await create(service, user, channel, publish_at=datetime(2030, 1, 1, 10, 0))


async def test_draft_quota(owner, monkeypatch):
    user, channel, service = owner
    monkeypatch.setattr(settings, "MAX_DRAFTS_PER_HOUR", 2)
    await create(service, user, channel)
    await create(service, user, channel)
    with pytest.raises(QuotaExceededError):
        await create(service, user, channel)


# ─── Права ────────────────────────────────────────────────────────────────────


async def test_bot_lost_post_rights(owner, tg, db):
    user, channel, service = owner
    tg.rights[BOT_ID] = MemberRights(status="administrator", is_admin=True, can_post=False, can_edit=False)

    with pytest.raises(PermissionDeniedError) as exc:
        await create(service, user, channel)
    assert exc.value.hint

    db.expire_all()
    refreshed = (await db.execute(select(Channel))).scalar_one()
    assert refreshed.bot_can_post is False


async def test_user_no_longer_admin_loses_channel(owner, tg, db):
    user, channel, service = owner
    tg.rights[OWNER_TG] = NOBODY

    with pytest.raises(NotFoundError):
        await create(service, user, channel)

    member = (await db.execute(select(ChannelMember))).scalar_one()
    assert member.revoked_at is not None
    listed = await ChannelService(db=db, tg=tg).list_for_user(user.id)
    assert listed.channels == []


async def test_admin_without_post_right_denied(owner, tg, db):
    user, channel, service = owner
    tg.rights[OWNER_TG] = MemberRights(status="administrator", is_admin=True, can_post=False, can_edit=False)

    with pytest.raises(PermissionDeniedError):
        await create(service, user, channel)
    member = (await db.execute(select(ChannelMember))).scalar_one()
    assert member.can_post is False and member.revoked_at is None


async def test_rights_are_cached(owner, tg):
    user, channel, service = owner
    tg.get_member_rights.reset_mock()
    await create(service, user, channel)
    await create(service, user, channel)
    # Бот и автор — по одному запросу getChatMember, дальше кэш
    assert tg.get_member_rights.await_count == 2


async def test_removed_from_allowlist(owner, monkeypatch):
    user, channel, service = owner
    monkeypatch.setattr(settings, "ALLOWED_TELEGRAM_IDS", "")
    with pytest.raises(PermissionDeniedError):
        await create(service, user, channel)


# ─── Подтверждение и публикация ───────────────────────────────────────────────


async def test_publish_requires_approval_then_button_schedules_now(owner):
    user, channel, service = owner
    post = await create(service, user, channel)

    waiting = (await service.publish_draft(user.id, post.id)).post
    assert waiting.status == "awaiting_approval"
    assert waiting.is_approved is False

    approved = await service.approve(user.id, post.id, revision=1, publish_now=True)
    assert approved.status == "scheduled"
    assert approved.is_approved is True
    assert approved.publish_at <= datetime.now(UTC)


async def test_approve_stale_revision_rejected(owner):
    user, channel, service = owner
    post = await create(service, user, channel)
    await service.update_draft(user.id, post.id, DraftUpdateIn(text="v2"))

    with pytest.raises(StalePreviewError, match="outdated"):
        await service.approve(user.id, post.id, revision=1, publish_now=True)
    ok = await service.approve(user.id, post.id, revision=2, publish_now=True)
    assert ok.status == "scheduled"


async def test_edit_after_approval_requires_new_approval(owner, db):
    """SPEC 1.1: правка подтверждённого поста снимает подтверждение."""
    user, channel, service = owner
    post = await create(service, user, channel)
    await service.schedule_draft(user.id, post.id, future())
    scheduled = await service.approve(user.id, post.id, revision=1, publish_now=False)
    assert scheduled.status == "scheduled" and scheduled.is_approved

    edited = (await service.update_draft(user.id, post.id, DraftUpdateIn(text="changed"))).post
    assert edited.status == "awaiting_approval"
    assert edited.revision == 2
    assert edited.is_approved is False

    row = (await db.execute(select(Post))).scalar_one()
    assert row.approved_revision is None and row.approved_at is None

    with pytest.raises(ConflictError):
        await service.approve(user.id, post.id, revision=1, publish_now=False)


async def test_schedule_keeps_time_on_approval(owner):
    user, channel, service = owner
    post = await create(service, user, channel)
    when = future(5)

    waiting = (await service.schedule_draft(user.id, post.id, when)).post
    assert waiting.status == "awaiting_approval"
    approved = await service.approve(user.id, post.id, revision=1, publish_now=False)
    assert approved.publish_at == when.astimezone(UTC).replace(microsecond=approved.publish_at.microsecond)


async def test_create_with_time_then_button_confirms_that_time(owner):
    user, channel, service = owner
    when = future(2)
    post = await create(service, user, channel, publish_at=when)

    approved = await service.approve(user.id, post.id, revision=1, publish_now=False)
    assert approved.status == "scheduled"
    assert abs((approved.publish_at - when).total_seconds()) < 1


async def test_without_require_approval_publish_goes_straight_to_queue(owner, db):
    user, channel, service = owner
    await set_require_approval(db, user, False)
    post = await create(service, user, channel)

    queued = (await service.publish_draft(user.id, post.id)).post
    assert queued.status == "scheduled" and queued.is_approved

    # Правка в очереди без подтверждения: остаётся в очереди, ревизия новая и подтверждена
    edited = (await service.update_draft(user.id, post.id, DraftUpdateIn(text="v2"))).post
    assert edited.status == "scheduled" and edited.is_approved and edited.revision == 2
    assert edited.publish_at is not None


async def test_double_approve_conflict(owner):
    user, channel, service = owner
    post = await create(service, user, channel)
    await service.approve(user.id, post.id, revision=1, publish_now=True)
    with pytest.raises(ConflictError, match="already"):
        await service.approve(user.id, post.id, revision=1, publish_now=True)


async def test_cancel_then_no_changes_allowed(owner):
    user, channel, service = owner
    post = await create(service, user, channel)
    await service.schedule_draft(user.id, post.id, future())
    cancelled = await service.cancel(user.id, post.id)
    assert cancelled.status == "cancelled"

    with pytest.raises(ConflictError):
        await service.update_draft(user.id, post.id, DraftUpdateIn(text="x"))
    with pytest.raises(ConflictError):
        await service.approve(user.id, post.id, revision=1, publish_now=True)


async def test_update_without_changes_keeps_revision(owner):
    user, channel, service = owner
    post = await create(service, user, channel, text="<b>Hello</b>")
    result = await service.update_draft(user.id, post.id, DraftUpdateIn(text="<b>Hello</b>"))
    assert result.post.revision == 1
    assert "Nothing changed." in result.warnings


async def test_update_can_remove_image(owner):
    user, channel, service = owner
    post = await create(service, user, channel, image_url="https://example.com/a.png")
    result = await service.update_draft(user.id, post.id, DraftUpdateIn(image_url=None))
    assert result.post.image_url is None and result.post.revision == 2


async def test_foreign_post_not_found(db, tg):
    other, other_channel = await link(db, tg, actor_tg=OTHER_TG, chat_id=-100777)
    service = PostService(db=db, tg=tg)
    created = await service.create_draft(other.id, DraftCreateIn(channel_id=other_channel.id, text="x"))
    foreign = created.post
    owner_user, _ = await link(db, tg)

    for call in (
        service.publish_draft(owner_user.id, foreign.id),
        service.cancel(owner_user.id, foreign.id),
        service.update_draft(owner_user.id, foreign.id, DraftUpdateIn(text="hack")),
    ):
        with pytest.raises(NotFoundError):
            await call


async def test_channel_post_cannot_be_managed(owner, db):
    user, channel, service = owner
    await ChannelPostService(db=db).save_channel_post(
        telegram_chat_id=CHAT_ID,
        chat_title=channel.title,
        chat_username=channel.username,
        telegram_message_id=10,
        text="live",
        published_at=datetime.now(UTC),
    )
    post_id = (await db.execute(select(Post.id))).scalar_one()
    with pytest.raises(ConflictError):
        await service.cancel(user.id, post_id)


async def test_events_journal_records_transitions(owner, db):
    user, channel, service = owner
    post = await create(service, user, channel)
    await service.publish_draft(user.id, post.id)
    await service.approve(user.id, post.id, revision=1, publish_now=True)

    events = (await db.execute(select(PostEvent).order_by(PostEvent.id))).scalars().all()
    assert [event.type for event in events] == ["created", "approval_requested", "approved", "scheduled"]
    assert events[1].payload["from"] == "draft" and events[1].payload["to"] == "awaiting_approval"
    assert all(event.user_id == user.id for event in events)


# ─── Чтение ───────────────────────────────────────────────────────────────────


async def test_list_posts_filters_and_links(owner, db):
    user, channel, service = owner
    first = await create(service, user, channel, text="first")
    await create(service, user, channel, text="second")
    await service.cancel(user.id, first.id)

    all_posts = await service.list_posts(user.id)
    assert [post.text for post in all_posts] == ["second", "first"]
    cancelled = await service.list_posts(user.id, status="cancelled")
    assert [post.id for post in cancelled] == [first.id]
    with pytest.raises(InvalidInputError):
        await service.list_posts(user.id, status="nope")


async def test_recent_posts_include_channel_posts_with_links(owner, db):
    user, channel, service = owner
    posts = ChannelPostService(db=db)
    for message_id in (5, 6):
        await posts.save_channel_post(
            telegram_chat_id=CHAT_ID,
            chat_title=channel.title,
            chat_username="chan",
            telegram_message_id=message_id,
            text=f"post {message_id}",
            published_at=datetime(2026, 12, 1, message_id, tzinfo=UTC),
        )
    await create(service, user, channel, text="draft is not recent")

    recent = await service.get_recent_posts(user.id, channel.id, limit=10)
    assert [post.text for post in recent] == ["post 6", "post 5"]
    assert recent[0].link == "https://t.me/chan/6"


async def test_private_channel_link(db, tg):
    user, channel = await link(db, tg, username=None)
    await ChannelPostService(db=db).save_channel_post(
        telegram_chat_id=CHAT_ID,
        chat_title=channel.title,
        chat_username=None,
        telegram_message_id=9,
        text="t",
        published_at=datetime.now(UTC),
    )
    recent = await PostService(db=db, tg=tg).get_recent_posts(user.id, channel.id)
    assert recent[0].link == "https://t.me/c/1234567890/9"


# ─── Каналы и стайлгайд ───────────────────────────────────────────────────────


async def test_list_channels_with_clock(owner, db, tg):
    user, channel, _ = owner
    result = await ChannelService(db=db, tg=tg).list_for_user(user.id)
    assert [item.id for item in result.channels] == [channel.id]
    assert result.channels[0].can_post is True
    assert result.clock.timezone == user.timezone
    assert result.clock.now_local.utcoffset() is not None


async def test_profile_get_default_then_partial_update(owner, db, tg):
    user, channel, _ = owner
    service = ChannelService(db=db, tg=tg)

    empty = await service.get_profile(user.id, channel.id)
    assert empty.profile.hashtags == [] and empty.profile.tone is None

    await service.update_profile(user.id, channel.id, ChannelProfileIn(tone="дружелюбный", hashtags=["#a"]))
    updated = await service.update_profile(user.id, channel.id, ChannelProfileIn(rules="без эмодзи"))
    assert (updated.tone, updated.hashtags, updated.rules) == ("дружелюбный", ["#a"], "без эмодзи")

    with pytest.raises(InvalidInputError):
        await service.update_profile(user.id, channel.id, ChannelProfileIn())

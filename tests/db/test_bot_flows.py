"""
Сценарии бота на живой БД (Telegram замокан): привязка канала, посты канала, импорт.
Проверяют и логику сервисов, и upsert-запросы репозиториев.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.enums import ImportOutcomeEnum, LinkOutcomeEnum, PostSourceEnum
from app.models import Channel, ChannelMember, Post, User
from app.schemas.telegram import TelegramUserIn
from app.services.channel_post_service import ChannelPostService
from app.services.channel_service import ChannelService
from app.services.user_service import UserService
from app.telegram.gateway import MemberRights

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

OWNER_TG = 1001
STRANGER_TG = 2002
CHAT_ID = -100500
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)

BOT_ADMIN = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=True)
BOT_GONE = MemberRights(status="left", is_admin=False, can_post=False, can_edit=False)
CREATOR = MemberRights(status="creator", is_admin=True, can_post=True, can_edit=True)


@pytest.fixture(autouse=True)
def allowlist(monkeypatch):
    monkeypatch.setattr(settings, "ALLOWED_TELEGRAM_IDS", str(OWNER_TG))


def make_tg(actor_rights: MemberRights = CREATOR) -> AsyncMock:
    tg = AsyncMock()
    tg.get_member_rights.return_value = actor_rights
    tg.notify.return_value = True
    return tg


async def link_channel(db, tg) -> LinkOutcomeEnum:
    return await ChannelService(db=db, tg=tg).handle_bot_membership(
        telegram_chat_id=CHAT_ID,
        title="Мой канал",
        username="my_channel",
        bot_rights=BOT_ADMIN,
        actor=TelegramUserIn(telegram_user_id=OWNER_TG, username="owner"),
    )


async def count(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


# ─── /start ───────────────────────────────────────────────────────────────────


async def test_register_from_telegram_sets_allowed_and_updates_name(db):
    service = UserService(db=db)
    await service.register_from_telegram(TelegramUserIn(telegram_user_id=OWNER_TG, first_name="A"))
    user = await service.register_from_telegram(TelegramUserIn(telegram_user_id=OWNER_TG, first_name="B"))

    assert user.is_allowed is True
    assert user.first_name == "B"
    assert user.timezone == settings.DEFAULT_TIMEZONE
    assert await count(db, User) == 1


async def test_register_from_telegram_stranger_not_allowed(db):
    user = await UserService(db=db).register_from_telegram(TelegramUserIn(telegram_user_id=STRANGER_TG))
    assert user.is_allowed is False


# ─── my_chat_member ───────────────────────────────────────────────────────────


async def test_link_channel_by_allowed_admin(db):
    tg = make_tg()
    assert await link_channel(db, tg) == LinkOutcomeEnum.linked

    channel = (await db.execute(select(Channel))).scalar_one()
    member = (await db.execute(select(ChannelMember))).scalar_one()
    assert channel.bot_can_post and channel.bot_can_edit
    assert member.role == "owner" and member.can_post and member.revoked_at is None
    tg.notify.assert_awaited_once()
    assert "подключён" in tg.notify.await_args.args[1]


async def test_relink_is_idempotent_and_says_updated(db):
    tg = make_tg()
    await link_channel(db, tg)
    await link_channel(db, tg)

    assert await count(db, Channel) == 1
    assert await count(db, ChannelMember) == 1
    assert "обновлены" in tg.notify.await_args.args[1]


async def test_link_refused_when_actor_not_admin(db):
    tg = make_tg(actor_rights=MemberRights.none())
    assert await link_channel(db, tg) == LinkOutcomeEnum.not_admin
    assert await count(db, ChannelMember) == 0


async def test_stranger_adds_bot_and_bot_leaves(db):
    tg = make_tg()
    outcome = await ChannelService(db=db, tg=tg).handle_bot_membership(
        telegram_chat_id=CHAT_ID,
        title="Чужой",
        username=None,
        bot_rights=BOT_ADMIN,
        actor=TelegramUserIn(telegram_user_id=STRANGER_TG),
    )
    assert outcome == LinkOutcomeEnum.not_allowed
    tg.leave_chat.assert_awaited_once_with(chat_id=CHAT_ID)
    assert await count(db, ChannelMember) == 0


async def test_bot_removed_notifies_owner(db):
    tg = make_tg()
    await link_channel(db, tg)
    tg.notify.reset_mock()

    outcome = await ChannelService(db=db, tg=tg).handle_bot_membership(
        telegram_chat_id=CHAT_ID,
        title="Мой канал",
        username="my_channel",
        bot_rights=BOT_GONE,
        actor=TelegramUserIn(telegram_user_id=OWNER_TG),
    )
    assert outcome == LinkOutcomeEnum.bot_removed
    channel = (await db.execute(select(Channel))).scalar_one()
    assert channel.bot_status == "left" and channel.bot_can_post is False
    tg.notify.assert_awaited_once()
    assert tg.notify.await_args.args[0] == OWNER_TG


# ─── channel_post ─────────────────────────────────────────────────────────────


async def test_channel_post_saved_then_edited(db):
    await link_channel(db, make_tg())
    service = ChannelPostService(db=db)

    common = dict(telegram_chat_id=CHAT_ID, chat_title="Мой канал", chat_username="my_channel")
    assert await service.save_channel_post(**common, telegram_message_id=7, text="v1", published_at=NOW)
    assert await service.save_channel_post(**common, telegram_message_id=7, text="v2", published_at=NOW)

    post = (await db.execute(select(Post))).scalar_one()
    assert post.text == "v2"
    assert post.source == PostSourceEnum.channel.value
    assert post.status == "published"


async def test_channel_post_unknown_channel_or_empty_ignored(db):
    service = ChannelPostService(db=db)
    assert not await service.save_channel_post(
        telegram_chat_id=-1,
        chat_title="x",
        chat_username=None,
        telegram_message_id=1,
        text="t",
        published_at=NOW,
    )
    await link_channel(db, make_tg())
    assert not await service.save_channel_post(
        telegram_chat_id=CHAT_ID,
        chat_title="x",
        chat_username=None,
        telegram_message_id=2,
        text=" ",
        published_at=NOW,
    )
    assert await count(db, Post) == 0


async def test_channel_post_refreshes_title(db):
    await link_channel(db, make_tg())
    await ChannelPostService(db=db).save_channel_post(
        telegram_chat_id=CHAT_ID,
        chat_title="Новое имя",
        chat_username="renamed",
        telegram_message_id=1,
        text="t",
        published_at=NOW,
    )
    db.expire_all()
    channel = (await db.execute(select(Channel))).scalar_one()
    assert (channel.title, channel.username) == ("Новое имя", "renamed")


# ─── Импорт пересланных постов ────────────────────────────────────────────────


async def test_import_forwarded_post_saved_then_duplicate(db):
    await link_channel(db, make_tg())
    service = ChannelPostService(db=db)
    kwargs = dict(
        actor_telegram_id=OWNER_TG,
        telegram_chat_id=CHAT_ID,
        telegram_message_id=3,
        text="old",
        published_at=NOW,
    )

    assert await service.import_forwarded_post(**kwargs) == ImportOutcomeEnum.saved
    assert await service.import_forwarded_post(**kwargs) == ImportOutcomeEnum.duplicate
    post = (await db.execute(select(Post))).scalar_one()
    assert post.source == PostSourceEnum.import_.value


async def test_import_does_not_overwrite_channel_post(db):
    await link_channel(db, make_tg())
    service = ChannelPostService(db=db)
    await service.save_channel_post(
        telegram_chat_id=CHAT_ID,
        chat_title="Мой канал",
        chat_username="my_channel",
        telegram_message_id=5,
        text="live",
        published_at=NOW,
    )
    outcome = await service.import_forwarded_post(
        actor_telegram_id=OWNER_TG,
        telegram_chat_id=CHAT_ID,
        telegram_message_id=5,
        text="fwd",
        published_at=NOW,
    )
    assert outcome == ImportOutcomeEnum.duplicate
    assert (await db.execute(select(Post.source))).scalar_one() == PostSourceEnum.channel.value


async def test_import_refused_for_unlinked_channel_and_non_member(db, monkeypatch):
    service = ChannelPostService(db=db)
    kwargs = dict(telegram_chat_id=CHAT_ID, telegram_message_id=1, text="t", published_at=NOW)

    assert (
        await service.import_forwarded_post(actor_telegram_id=OWNER_TG, **kwargs)
        == ImportOutcomeEnum.not_linked
    )

    await link_channel(db, make_tg())
    # Второй допущенный пользователь, но канал не его
    monkeypatch.setattr(settings, "ALLOWED_TELEGRAM_IDS", f"{OWNER_TG},{STRANGER_TG}")
    await UserService(db=db).register_from_telegram(TelegramUserIn(telegram_user_id=STRANGER_TG))
    assert (
        await service.import_forwarded_post(actor_telegram_id=STRANGER_TG, **kwargs)
        == ImportOutcomeEnum.not_member
    )


async def test_import_refused_for_not_allowed_user(db):
    outcome = await ChannelPostService(db=db).import_forwarded_post(
        actor_telegram_id=STRANGER_TG,
        telegram_chat_id=CHAT_ID,
        telegram_message_id=1,
        text="t",
        published_at=NOW,
    )
    assert outcome == ImportOutcomeEnum.not_allowed

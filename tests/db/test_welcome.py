"""Приветствие новым подписчикам канала (SPEC 1.4)."""

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.core.errors import InvalidInputError, PermissionDeniedError
from app.enums.welcome import WelcomeOutcomeEnum
from app.schemas.welcome import WelcomeButton, WelcomeIn
from app.services.welcome_service import Recipient, WelcomeService
from app.telegram.gateway import MemberRights, RejectedError, TransientDeliveryError
from tests.db.test_media import upload
from tests.db.test_post_service import BOT_ID, CHAT_ID, OTHER_TG, OWNER_TG, link, setup_env  # noqa: F401
from tests.db.test_preview import PreviewTelegram

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

SUBSCRIBER_TG = 7007
ALI = Recipient(first_name="Ali", last_name="K")
WELCOMER = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=True, can_welcome=True)


class WelcomeTelegram(PreviewTelegram):
    def __init__(self):
        super().__init__()
        self.rights[BOT_ID] = WELCOMER
        self.send_ephemeral = AsyncMock()


@pytest.fixture
def tg() -> WelcomeTelegram:
    return WelcomeTelegram()


@pytest_asyncio.fixture
async def owner(db, tg):
    user, channel = await link(db, tg)
    return user, channel, WelcomeService(db=db, tg=tg)


def button(text="Rules", url="https://t.me/rules") -> WelcomeButton:
    return WelcomeButton(text=text, url=url)


async def test_set_saves_and_sends_preview(owner, tg):
    user, channel, service = owner
    tg.notify.reset_mock()
    result = await service.set(
        user.id, channel.id, WelcomeIn(text="<h2>Hi</h2><p>Welcome!</p>", buttons=[[button()]])
    )
    assert result.warnings == []
    assert result.welcome.configured and result.welcome.enabled
    assert result.welcome.bot_can_send_welcome is True

    # Превью: подпись и само приветствие с кнопками в личку автора
    tg.notify.assert_awaited_once()
    chat_id, rendered, markup = tg.send_rendered.await_args.args[:3]
    assert chat_id == OWNER_TG and rendered.mode.value == "rich" and "Welcome!" in rendered.html
    assert markup.inline_keyboard[0][0].url == "https://t.me/rules"

    again = await service.get(user.id, channel.id)
    assert again.text == "<h2>Hi</h2><p>Welcome!</p>"


async def test_partial_update_and_validation(owner):
    user, channel, service = owner
    with pytest.raises(InvalidInputError):
        await service.set(user.id, channel.id, WelcomeIn(enabled=False))
    await service.set(user.id, channel.id, WelcomeIn(text="<p>One</p>", buttons=[[button()]]))
    off = await service.set(user.id, channel.id, WelcomeIn(enabled=False))
    assert off.welcome.enabled is False
    assert off.welcome.text == "<p>One</p>" and off.welcome.buttons == [[button()]]
    cleared = await service.set(user.id, channel.id, WelcomeIn(buttons=[]))
    assert cleared.welcome.buttons == []
    with pytest.raises(InvalidInputError):
        await service.set(user.id, channel.id, WelcomeIn(text="<b>broken"))


async def test_warns_when_bot_has_no_welcome_right(owner, tg):
    user, channel, service = owner
    tg.rights[BOT_ID] = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=True)
    result = await service.set(user.id, channel.id, WelcomeIn(text="<p>Hi</p>"))
    assert any("Welcome messages" in warning for warning in result.warnings)
    assert result.welcome.bot_can_send_welcome is False


async def test_user_without_post_right_cannot_set(db, tg):
    user, channel = await link(db, tg)
    tg.rights[OWNER_TG] = MemberRights(status="administrator", is_admin=True, can_post=False, can_edit=False)
    with pytest.raises(PermissionDeniedError):
        await WelcomeService(db=db, tg=tg).set(user.id, channel.id, WelcomeIn(text="<p>Hi</p>"))


async def test_media_from_upload_and_file_ids_remembered(db, owner, tg):
    user, channel, service = owner
    upload_id = await upload(db, OWNER_TG)
    result = await service.set(
        user.id, channel.id, WelcomeIn(text=f'<p>Hi</p><video src="upload:{upload_id}"></video>')
    )
    assert result.warnings == []
    rendered = tg.send_rendered.await_args.args[1]
    assert [item.kind for item in rendered.rich_media] == ["video"]
    with pytest.raises(InvalidInputError):
        await service.set(user.id, channel.id, WelcomeIn(text=f'<img src="upload:{upload_id}"/>'))


async def test_on_subscribed_sends_ephemeral(owner, tg):
    user, channel, service = owner
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.skipped

    await service.set(user.id, channel.id, WelcomeIn(text="<p>Hi</p>", buttons=[[button()]]))
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.sent
    chat_id, receiver, rendered, markup = tg.send_ephemeral.await_args.args
    assert (chat_id, receiver) == (CHAT_ID, SUBSCRIBER_TG)
    assert rendered.html == "<p>Hi</p>" and markup.inline_keyboard[0][0].text == "Rules"
    assert (await service.get(user.id, channel.id)).sent_count == 1

    await service.set(user.id, channel.id, WelcomeIn(enabled=False))
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.skipped
    # Чужой канал
    assert await service.on_subscribed(-100999, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.skipped


async def test_failure_notifies_author_once(owner, tg):
    user, channel, service = owner
    await service.set(user.id, channel.id, WelcomeIn(text="<p>Hi</p>"))
    tg.notify.reset_mock()
    tg.send_ephemeral.side_effect = RejectedError("Bad Request: BOT_NOT_ADMIN")

    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.failed
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG + 1, ALI) == WelcomeOutcomeEnum.failed
    tg.notify.assert_awaited_once()
    assert "Приветственные сообщения" in tg.notify.await_args.args[1]
    assert "BOT_NOT_ADMIN" in (await service.get(user.id, channel.id)).last_error

    # Заработало — ошибка сброшена, следующая снова придёт автору
    tg.send_ephemeral.side_effect = None
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.sent
    assert (await service.get(user.id, channel.id)).last_error is None
    tg.send_ephemeral.side_effect = RejectedError("Bad Request: something else")
    await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI)
    assert tg.notify.await_count == 2


async def test_transient_failure_is_not_recorded(owner, tg):
    user, channel, service = owner
    await service.set(user.id, channel.id, WelcomeIn(text="<p>Hi</p>"))
    tg.notify.reset_mock()
    tg.send_ephemeral.side_effect = TransientDeliveryError("timeout")
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, ALI) == WelcomeOutcomeEnum.failed
    tg.notify.assert_not_awaited()
    assert (await service.get(user.id, channel.id)).last_error is None


async def test_placeholders_filled_and_escaped(owner, tg):
    user, channel, service = owner
    result = await service.set(
        user.id,
        channel.id,
        WelcomeIn(
            text="<h2>Привет, {name}!</h2><p>{full_name}, добро пожаловать в {channel}. {age}</p>",
            buttons=[[button(text="Для {name}")]],
        ),
    )
    assert any("{age}" in warning for warning in result.warnings)
    # В базе — шаблон, не имя
    assert "{name}" in result.welcome.text

    evil = Recipient(first_name="<b>Eve</b>", last_name=None)
    assert await service.on_subscribed(CHAT_ID, SUBSCRIBER_TG, evil) == WelcomeOutcomeEnum.sent
    _, _, rendered, markup = tg.send_ephemeral.await_args.args
    assert "<h2>Привет, &lt;b&gt;Eve&lt;/b&gt;!</h2>" in rendered.html
    assert "&lt;b&gt;Eve&lt;/b&gt;, добро пожаловать в Channel" in rendered.html
    assert "{age}" in rendered.html
    assert markup.inline_keyboard[0][0].text == "Для <b>Eve</b>"

    # Превью — с именем автора
    preview = tg.send_rendered.await_args.args[1]
    assert "{name}" not in preview.html

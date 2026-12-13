import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetChatMember
from aiogram.types import (
    ChatMemberAdministrator,
    ChatMemberLeft,
    ChatMemberOwner,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    User,
)

from app.bot.keyboards import add_to_channel_keyboard
from app.enums import ImportOutcomeEnum
from app.telegram import texts
from app.telegram.gateway import MemberRights, RejectedError, TelegramGateway
from app.telegram.renderer import render_post

TG_USER = User(id=1, is_bot=False, first_name="A")

ADMIN_KWARGS = dict(
    user=TG_USER,
    can_be_edited=False,
    is_anonymous=False,
    can_manage_chat=True,
    can_delete_messages=True,
    can_manage_video_chats=False,
    can_restrict_members=False,
    can_promote_members=False,
    can_change_info=False,
    can_invite_users=False,
    can_post_stories=False,
    can_edit_stories=False,
    can_delete_stories=False,
    can_send_welcome_messages=False,
)


def test_member_rights_owner_has_everything():
    rights = MemberRights.from_member(ChatMemberOwner(user=TG_USER, is_anonymous=False))
    assert rights == MemberRights(
        status="creator", is_admin=True, can_post=True, can_edit=True, can_welcome=True
    )


def test_member_rights_admin_reads_flags():
    member = ChatMemberAdministrator(**ADMIN_KWARGS, can_post_messages=True, can_edit_messages=False)
    rights = MemberRights.from_member(member)
    assert rights.is_admin and rights.can_post and not rights.can_edit


def test_member_rights_admin_missing_flags_means_false():
    rights = MemberRights.from_member(ChatMemberAdministrator(**ADMIN_KWARGS))
    assert rights.is_admin and not rights.can_post


def test_member_rights_left():
    rights = MemberRights.from_member(ChatMemberLeft(user=TG_USER))
    assert rights == MemberRights(status="left", is_admin=False, can_post=False, can_edit=False)


def test_texts_escape_channel_title():
    text = texts.channel_linked(
        "<b>evil</b>",
        bot_rights=MemberRights.none(),
        actor_rights=MemberRights.none(),
        is_new=True,
    )
    assert "&lt;b&gt;evil&lt;/b&gt;" in text
    assert "<b>evil</b>" not in text


def test_channel_linked_warns_about_missing_bot_rights():
    bot = MemberRights(status="administrator", is_admin=True, can_post=False, can_edit=False)
    owner = MemberRights(status="creator", is_admin=True, can_post=True, can_edit=True)
    text = texts.channel_linked("C", bot, owner, is_new=True)
    assert "нет права публиковать" in text
    assert "Можно писать посты" not in text


def test_import_result_silent_for_empty():
    assert texts.import_result(ImportOutcomeEnum.empty, "C") is None
    for outcome in ImportOutcomeEnum:
        if outcome is not ImportOutcomeEnum.empty:
            assert texts.import_result(outcome, "C")


def test_add_to_channel_deeplink():
    keyboard = add_to_channel_keyboard("my_bot")
    url = keyboard.inline_keyboard[0][0].url
    assert url == "https://t.me/my_bot?startchannel&admin=post_messages+edit_messages"


# ─── getChatMember: «member list is inaccessible» → список администраторов ─────


class AdminListBot:
    """Бот, у которого getChatMember в канале недоступен, а getChatAdministrators — да."""

    def __init__(self, admins, error: str = "Bad Request: member list is inaccessible"):
        self.admins = admins
        self.error = error

    async def get_chat_member(self, chat_id, user_id):
        raise TelegramBadRequest(method=GetChatMember(chat_id=chat_id, user_id=user_id), message=self.error)

    async def get_chat_administrators(self, chat_id):
        return self.admins


@pytest.mark.asyncio
async def test_member_rights_fall_back_to_admin_list():
    admin = ChatMemberAdministrator(**ADMIN_KWARGS, can_post_messages=True, can_edit_messages=True)
    rights = await TelegramGateway(AdminListBot([admin])).get_member_rights(chat_id=-100, user_id=TG_USER.id)
    assert rights.is_admin and rights.can_post and rights.can_edit


@pytest.mark.asyncio
async def test_member_rights_admin_list_without_user_means_none():
    owner = ChatMemberOwner(user=User(id=2, is_bot=False, first_name="B"), is_anonymous=False)
    rights = await TelegramGateway(AdminListBot([owner])).get_member_rights(chat_id=-100, user_id=TG_USER.id)
    assert rights == MemberRights.none()


@pytest.mark.asyncio
async def test_member_rights_other_bad_request_is_none():
    bot = AdminListBot([], error="Bad Request: chat not found")
    assert await TelegramGateway(bot).get_member_rights(chat_id=-100, user_id=1) == MemberRights.none()


def test_member_rights_admin_welcome_flag():
    kwargs = {**ADMIN_KWARGS, "can_send_welcome_messages": True}
    assert MemberRights.from_member(ChatMemberAdministrator(**kwargs)).can_welcome
    assert not MemberRights.from_member(ChatMemberAdministrator(**ADMIN_KWARGS)).can_welcome


class RichBot:
    """Бот, который запоминает send_rich_message или отвечает ошибкой."""

    def __init__(self, error: str | None = None):
        self.error = error
        self.calls = []

    async def send_rich_message(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise TelegramBadRequest(method=GetChatMember(chat_id=1, user_id=1), message=self.error)


@pytest.mark.asyncio
async def test_send_ephemeral_passes_receiver_and_markup():
    bot = RichBot()
    rendered = render_post("<p>Hi</p>", (), "rich")
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="A", url="https://t.me/a")]])
    await TelegramGateway(bot).send_ephemeral(-100, 7, rendered, markup)
    [call] = bot.calls
    assert call["chat_id"] == -100 and call["reply_markup"] is markup
    assert call["ephemeral_message_parameters"].receiver_user_id == 7
    assert call["rich_message"].html == "<p>Hi</p>"


@pytest.mark.asyncio
async def test_send_ephemeral_rejected():
    rendered = render_post("<p>Hi</p>", (), "rich")
    with pytest.raises(RejectedError, match="BOT_NOT_ADMIN"):
        await TelegramGateway(RichBot("Bad Request: BOT_NOT_ADMIN")).send_ephemeral(-100, 7, rendered)
    with pytest.raises(ValueError):
        await TelegramGateway(RichBot()).send_ephemeral(-100, 7, render_post("Hi"))

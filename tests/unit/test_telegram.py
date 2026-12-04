from aiogram.types import ChatMemberAdministrator, ChatMemberLeft, ChatMemberOwner, User

from app.bot.keyboards import add_to_channel_keyboard
from app.enums import ImportOutcomeEnum
from app.telegram import texts
from app.telegram.gateway import MemberRights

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
    assert rights == MemberRights(status="creator", is_admin=True, can_post=True, can_edit=True)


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

"""Превью в личке: отправка, правка на месте, замена, недоставка, устаревшие кнопки."""

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.core.errors import InvalidInputError, StalePreviewError
from app.schemas.post import DraftCreateIn, DraftUpdateIn
from app.services.post_service import PostService
from app.services.preview_service import PreviewService
from app.telegram.gateway import DeliveryError, ReplaceNeededError, SentMessage
from app.telegram.renderer import RenderModeEnum
from tests.db.test_post_service import (
    OWNER_TG,
    FakeTelegram,
    link,
    set_require_approval,
    setup_env,  # noqa: F401 — autouse-фикстура
)

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

IMAGE = "https://example.com/a.png"


class PreviewTelegram(FakeTelegram):
    """FakeTelegram + отправка сообщений: каждое новое получает следующий message_id."""

    def __init__(self):
        super().__init__()
        self.next_id = 100
        self.send_rendered = AsyncMock(side_effect=self._send)
        self.edit_rendered = AsyncMock(side_effect=self._edit)
        self.discard_message = AsyncMock()
        self.edit_markup = AsyncMock()

    async def _send(self, chat_id, rendered, reply_markup=None, media_bytes=None):
        self.next_id += 1
        # Как Telegram: у отправленного фото или видео появляется file_id
        file_id = "file-xyz" if rendered.has_media_file else None
        rich_ids = tuple(f"rich-file-{i}" for i in range(len(rendered.rich_media)))
        return SentMessage(message_id=self.next_id, file_id=file_id, media_file_ids=rich_ids)

    async def _edit(
        self, chat_id, message_id, rendered, reply_markup=None, media_bytes=None, keep_media=False
    ):
        return SentMessage(message_id=message_id)


class FakeImages:
    """MediaFetcher: fetch(kind, url) → байты."""

    def __init__(self):
        self.fetch = AsyncMock(return_value=b"png-bytes")


@pytest.fixture
def tg() -> PreviewTelegram:
    return PreviewTelegram()


@pytest.fixture
def images() -> FakeImages:
    return FakeImages()


@pytest_asyncio.fixture
async def owner(db, tg, images):
    user, channel = await link(db, tg)
    service = PostService(db=db, tg=tg, preview=PreviewService(db=db, tg=tg, fetcher=images))
    return user, channel, service


async def create(service, user, channel, text="<b>Hello</b>", **kwargs):
    return await service.create_draft(user.id, DraftCreateIn(channel_id=channel.id, text=text, **kwargs))


def callback_data(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


async def test_create_draft_sends_preview_to_author(owner, tg):
    user, channel, service = owner
    result = await create(service, user, channel)

    tg.send_rendered.assert_awaited_once()
    chat_id, rendered = tg.send_rendered.await_args.args[:2]
    assert chat_id == OWNER_TG
    assert rendered.mode == RenderModeEnum.text
    post = await service.repo.get(result.post.id)
    assert post.preview_message_id == 101


async def test_photo_is_downloaded_once_and_file_id_saved(owner, tg, images):
    user, channel, service = owner
    result = await create(service, user, channel, image_url=IMAGE)

    images.fetch.assert_awaited_once_with("photo", IMAGE)
    assert tg.send_rendered.await_args.args[3] == b"png-bytes"
    post = await service.repo.get(result.post.id)
    assert post.media[0].file_id == "file-xyz"
    assert result.post.media[0].url == IMAGE

    # Правка текста: картинка уже в Telegram, повторно не скачивается, меняется только подпись
    await service.update_draft(user.id, post.id, DraftUpdateIn(text="<b>New</b>"))
    images.fetch.assert_awaited_once()
    rendered, _, media_bytes = tg.edit_rendered.await_args.args[2:]
    assert rendered.file_id == "file-xyz" and media_bytes is None
    assert tg.edit_rendered.await_args.kwargs["keep_media"] is True


async def test_broken_image_rejected_before_save(owner, images):
    user, channel, service = owner
    images.fetch.side_effect = InvalidInputError("Image download failed: HTTP 404")
    with pytest.raises(InvalidInputError):
        await create(service, user, channel, image_url=IMAGE)
    assert await service.list_posts(user.id) == []


async def test_update_edits_preview_in_place(owner, tg):
    user, channel, service = owner
    post = (await create(service, user, channel)).post

    await service.update_draft(user.id, post.id, DraftUpdateIn(text="<b>Changed</b>"))

    tg.send_rendered.assert_awaited_once()
    assert tg.edit_rendered.await_args.args[1] == 101
    # Кнопки новой ревизии
    assert f"pv:now:{post.id}:2" in callback_data(tg.edit_rendered.await_args.args[3])


async def test_changed_message_type_replaces_preview(owner, tg):
    user, channel, service = owner
    post = (await create(service, user, channel)).post
    tg.edit_rendered.side_effect = ReplaceNeededError("there is no text in the message to edit")

    await service.update_draft(user.id, post.id, DraftUpdateIn(image_url=IMAGE))

    tg.discard_message.assert_awaited_once_with(OWNER_TG, 101)
    assert tg.send_rendered.await_count == 2
    assert (await service.repo.get(post.id)).preview_message_id == 102


async def test_undelivered_preview_keeps_draft_and_warns(owner, tg):
    user, channel, service = owner
    tg.send_rendered.side_effect = DeliveryError("Forbidden: bot can't initiate conversation")

    result = await create(service, user, channel)

    assert result.post.status == "draft"
    assert any("/start" in warning for warning in result.warnings)
    assert (await service.repo.get(result.post.id)).preview_message_id is None


async def test_publish_request_refreshes_buttons(owner, tg, db):
    user, channel, service = owner
    await set_require_approval(db, user, True)
    post = (await create(service, user, channel)).post

    result = await service.publish_draft(user.id, post.id)

    assert result.post.status == "awaiting_approval"
    assert tg.edit_rendered.await_count == 1


async def test_approve_stale_revision_raises_stale_preview(owner, db):
    user, channel, service = owner
    await set_require_approval(db, user, True)
    post = (await create(service, user, channel)).post
    user_id = user.id
    await service.update_draft(user_id, post.id, DraftUpdateIn(text="<b>v2</b>"))

    with pytest.raises(StalePreviewError):
        await service.approve(user_id, post.id, revision=1, publish_now=True)
    # Как в хендлере кнопок: после ошибки транзакция откатывается
    await db.rollback()

    approved = await service.approve(user_id, post.id, revision=2, publish_now=True)
    assert approved.status == "scheduled"


async def test_cancel_updates_preview_and_status_hint(owner, tg):
    user, channel, service = owner
    post = (await create(service, user, channel)).post

    await service.cancel(user.id, post.id)

    markup = tg.edit_rendered.await_args.args[3]
    assert [b.text for row in markup.inline_keyboard for b in row][-1] == "❌ Отменён"
    assert await service.status_hint(user.id, post.id) == "Отменён."

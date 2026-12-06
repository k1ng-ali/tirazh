"""Планировщик без БД: классификация ошибок Telegram и повторы отправки."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.methods import SendMessage
from aiogram.types import Message

from app.services import publisher_service
from app.services.publisher_service import PublishError, PublisherService
from app.telegram.gateway import (
    UPLOAD_TIMEOUT_SECONDS,
    DeliveryError,
    RejectedError,
    RetryAfterError,
    SentMessage,
    TelegramGateway,
    TransientDeliveryError,
    _delivery_error,
)

METHOD = SendMessage(chat_id=1, text="x")


# ─── Классификация ошибок ─────────────────────────────────────────────────────


def test_retry_after_keeps_delay():
    error = _delivery_error(TelegramRetryAfter(METHOD, "Too Many Requests", retry_after=7))
    assert isinstance(error, RetryAfterError) and error.retry_after == 7


@pytest.mark.parametrize("exc_class", [TelegramNetworkError, TelegramServerError])
def test_network_and_server_errors_are_transient(exc_class):
    error = _delivery_error(exc_class(METHOD, "boom"))
    assert isinstance(error, TransientDeliveryError) and not isinstance(error, RetryAfterError)


@pytest.mark.parametrize("exc_class", [TelegramBadRequest, TelegramForbiddenError, TelegramEntityTooLarge])
def test_rejections_are_permanent(exc_class):
    error = _delivery_error(exc_class(METHOD, "Bad Request: chat not found"))
    assert isinstance(error, DeliveryError) and not isinstance(error, TransientDeliveryError)
    # 400 — Telegram не принял само сообщение: превью подскажет ИИ исправить пост
    assert isinstance(error, RejectedError) == (exc_class is TelegramBadRequest)


@pytest.mark.asyncio
async def test_send_rendered_wraps_aiogram_errors():
    from app.telegram.renderer import render_post

    bot = MagicMock()
    bot.send_message = AsyncMock(side_effect=TelegramRetryAfter(METHOD, "flood", retry_after=3))
    with pytest.raises(RetryAfterError):
        await TelegramGateway(bot).send_rendered(1, render_post("hi"))

    bot.send_message = AsyncMock(side_effect=TelegramForbiddenError(METHOD, "bot was kicked"))
    with pytest.raises(DeliveryError) as info:
        await TelegramGateway(bot).send_rendered(1, render_post("hi"))
    assert not isinstance(info.value, TransientDeliveryError)


# ─── Видео ────────────────────────────────────────────────────────────────────


def video_rendered(file_id=None, url="https://example.com/v.mp4"):
    from types import SimpleNamespace

    from app.telegram.renderer import render_post

    return render_post("<b>hi</b>", [SimpleNamespace(kind="video", url=url, file_id=file_id)])


@pytest.mark.asyncio
async def test_send_video_uploads_bytes_and_returns_file_id():
    from aiogram.types import BufferedInputFile

    bot = MagicMock()
    message = MagicMock(spec=Message, message_id=9, photo=None, rich_message=None)
    message.video = MagicMock(file_id="vid-file")
    bot.send_video = AsyncMock(return_value=message)

    sent = await TelegramGateway(bot).send_rendered(1, video_rendered(), media_bytes=b"mp4")

    kwargs = bot.send_video.await_args.kwargs
    assert isinstance(kwargs["video"], BufferedInputFile)
    assert kwargs["supports_streaming"] is True and kwargs["caption"] == "<b>hi</b>"
    # Загрузка файла — с увеличенным таймаутом
    assert kwargs["request_timeout"] == UPLOAD_TIMEOUT_SECONDS
    assert sent == SentMessage(message_id=9, file_id="vid-file")


@pytest.mark.asyncio
async def test_send_video_by_file_id_uses_default_timeout():
    bot = MagicMock()
    bot.send_video = AsyncMock(return_value=True)
    await TelegramGateway(bot).send_rendered(1, video_rendered(file_id="vid-file"))
    kwargs = bot.send_video.await_args.kwargs
    assert kwargs["video"] == "vid-file" and kwargs["request_timeout"] is None


@pytest.mark.asyncio
async def test_edit_video_replaces_media_or_only_caption():
    from aiogram.types import InputMediaVideo

    bot = MagicMock()
    bot.edit_message_media = AsyncMock(return_value=True)
    bot.edit_message_caption = AsyncMock(return_value=True)
    gateway = TelegramGateway(bot)

    await gateway.edit_rendered(1, 2, video_rendered(file_id="vid-file"))
    media = bot.edit_message_media.await_args.kwargs["media"]
    assert isinstance(media, InputMediaVideo) and media.media == "vid-file" and media.supports_streaming

    await gateway.edit_rendered(1, 2, video_rendered(file_id="vid-file"), keep_media=True)
    assert bot.edit_message_caption.await_args.kwargs["caption"] == "<b>hi</b>"
    bot.edit_message_media.assert_awaited_once()


# ─── Повторы отправки ─────────────────────────────────────────────────────────


def make_publisher(send_side_effect) -> tuple[PublisherService, AsyncMock, AsyncMock]:
    tg = MagicMock()
    tg.send_rendered = AsyncMock(side_effect=send_side_effect)
    sleep = AsyncMock()
    service = PublisherService(db=MagicMock(), tg=tg, preview=MagicMock(), sleep=sleep)
    service._ensure_rights = AsyncMock()
    return service, tg.send_rendered, sleep


def post_and_channel():
    post = MagicMock(id=1, text="hi", media=[], revision=2, approved_revision=2)
    channel = MagicMock(telegram_chat_id=-100, title="C")
    return post, channel, MagicMock()


@pytest.mark.asyncio
async def test_retry_after_waits_and_retries():
    service, send, sleep = make_publisher([RetryAfterError("flood", 3), SentMessage(message_id=5)])
    sent = await service._deliver(*post_and_channel())
    assert sent.message_id == 5
    sleep.assert_awaited_once_with(3)
    # В канал — без кнопок
    assert send.await_args.args[2] is None


@pytest.mark.asyncio
async def test_rate_limit_budget_exhausted_fails(monkeypatch):
    monkeypatch.setattr(publisher_service, "RATE_LIMIT_BUDGET_SECONDS", 10.0)
    service, _, sleep = make_publisher([RetryAfterError("flood", 6), RetryAfterError("flood", 6)])
    with pytest.raises(PublishError, match="rate limit"):
        await service._deliver(*post_and_channel())
    sleep.assert_awaited_once_with(6)


@pytest.mark.asyncio
async def test_transient_errors_retried_with_backoff():
    service, send, sleep = make_publisher(
        [TransientDeliveryError("timeout"), TransientDeliveryError("timeout"), SentMessage(message_id=9)]
    )
    assert (await service._deliver(*post_and_channel())).message_id == 9
    assert [call.args[0] for call in sleep.await_args_list] == [2.0, 5.0]


@pytest.mark.asyncio
async def test_transient_errors_give_up_after_max_attempts():
    service, send, sleep = make_publisher([TransientDeliveryError("timeout")] * 3)
    with pytest.raises(PublishError, match="unavailable"):
        await service._deliver(*post_and_channel())
    assert send.await_count == 3 and sleep.await_count == 2


@pytest.mark.asyncio
async def test_permanent_error_fails_without_retry():
    service, send, sleep = make_publisher([DeliveryError("Bad Request: chat not found")])
    with pytest.raises(PublishError, match="chat not found"):
        await service._deliver(*post_and_channel())
    assert send.await_count == 1
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_unapproved_revision_is_not_sent():
    service, send, _ = make_publisher([SentMessage(message_id=1)])
    post, channel, author = post_and_channel()
    post.approved_revision = 1
    with pytest.raises(PublishError, match="not approved"):
        await service._deliver(post, channel, author)
    send.assert_not_awaited()

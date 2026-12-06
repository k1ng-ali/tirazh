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

from app.services import publisher_service
from app.services.publisher_service import PublishError, PublisherService
from app.telegram.gateway import (
    DeliveryError,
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
    assert type(error) is DeliveryError


@pytest.mark.asyncio
async def test_send_rendered_wraps_aiogram_errors():
    from app.telegram.renderer import render_post

    bot = MagicMock()
    bot.send_message = AsyncMock(side_effect=TelegramRetryAfter(METHOD, "flood", retry_after=3))
    with pytest.raises(RetryAfterError):
        await TelegramGateway(bot).send_rendered(1, render_post("hi", None, None))

    bot.send_message = AsyncMock(side_effect=TelegramForbiddenError(METHOD, "bot was kicked"))
    with pytest.raises(DeliveryError) as info:
        await TelegramGateway(bot).send_rendered(1, render_post("hi", None, None))
    assert not isinstance(info.value, TransientDeliveryError)


# ─── Повторы отправки ─────────────────────────────────────────────────────────


def make_publisher(send_side_effect) -> tuple[PublisherService, AsyncMock, AsyncMock]:
    tg = MagicMock()
    tg.send_rendered = AsyncMock(side_effect=send_side_effect)
    sleep = AsyncMock()
    service = PublisherService(db=MagicMock(), tg=tg, preview=MagicMock(), sleep=sleep)
    service._ensure_rights = AsyncMock()
    return service, tg.send_rendered, sleep


def post_and_channel():
    post = MagicMock(id=1, text="hi", image_url=None, image_file_id=None, revision=2, approved_revision=2)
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

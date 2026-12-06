from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.errors import InvalidInputError
from app.telegram.links import post_link
from app.telegram.media_fetcher import ensure_public_host
from app.telegram.preview_keyboard import PreviewAction, preview_keyboard, status_text
from app.telegram.renderer import RenderModeEnum, render_post

# ─── Отрисовка ────────────────────────────────────────────────────────────────


def media(kind="photo", url="https://example.com/a.png", file_id=None):
    return SimpleNamespace(kind=kind, url=url, file_id=file_id)


def test_render_post_text_only():
    rendered = render_post("<b>Hi</b>")
    assert rendered.mode == RenderModeEnum.text
    assert rendered.html == "<b>Hi</b>"
    assert not rendered.has_media_file


def test_render_post_short_text_with_image_is_photo():
    rendered = render_post("<b>Hi</b>", [media(file_id="file-1")])
    assert rendered.mode == RenderModeEnum.photo
    assert rendered.file_id == "file-1"
    assert rendered.has_media_file


def test_render_post_caption_limit_counts_visible_text():
    # 1024 видимых символа + теги — ещё подпись
    rendered = render_post("<b>" + "a" * 1024 + "</b>", [media()])
    assert rendered.mode == RenderModeEnum.photo


def test_render_post_long_text_with_image_uses_link_preview():
    rendered = render_post("a" * 1025, [media(file_id="file-1")])
    assert rendered.mode == RenderModeEnum.text_with_image_preview
    assert rendered.media_url == "https://example.com/a.png"
    # file_id в превью ссылки не используется
    assert rendered.file_id is None
    assert not rendered.has_media_file


def test_render_post_video_is_video_with_caption():
    rendered = render_post("<b>Hi</b>", [media(kind="video", url=None, file_id="vid-1")])
    assert rendered.mode == RenderModeEnum.video
    assert rendered.file_id == "vid-1" and rendered.has_media_file


def test_render_post_uploaded_photo_never_uses_link_preview():
    # У загрузки нет URL — превью ссылки невозможно (длинный текст отсекает валидация)
    rendered = render_post("a" * 1025, [media(url=None, file_id="file-1")])
    assert rendered.mode == RenderModeEnum.photo


# ─── Ссылки ───────────────────────────────────────────────────────────────────


def test_post_link_public_and_private():
    public = SimpleNamespace(username="chan", telegram_chat_id=-1001234567890)
    private = SimpleNamespace(username=None, telegram_chat_id=-1001234567890)
    assert post_link(public, 5) == "https://t.me/chan/5"
    assert post_link(private, 5) == "https://t.me/c/1234567890/5"
    assert post_link(public, None) is None


# ─── Кнопки ───────────────────────────────────────────────────────────────────


def make_post(status: str, publish_at: datetime | None = None, **kwargs):
    defaults = dict(id=7, revision=3, status=status, publish_at=publish_at, error=None)
    return SimpleNamespace(**{**defaults, **kwargs})


CHANNEL = SimpleNamespace(title="Канал", username="chan", telegram_chat_id=-100123)


def buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


def test_callback_data_roundtrip_and_fits_limit():
    packed = PreviewAction(action="now", post_id=123456789, revision=42).pack()
    assert len(packed.encode()) <= 64
    data = PreviewAction.unpack(packed)
    assert (data.action, data.post_id, data.revision) == ("now", 123456789, 42)


def test_keyboard_draft_without_time():
    markup = preview_keyboard(make_post("draft"), CHANNEL, "Asia/Tashkent")
    actions = [PreviewAction.unpack(b.callback_data).action for b in buttons(markup)]
    assert actions == ["info", "now", "cancel"]
    assert all(PreviewAction.unpack(b.callback_data).revision == 3 for b in buttons(markup))


def test_keyboard_draft_with_future_time_shows_local_time():
    when = datetime(2030, 1, 5, 4, 0, tzinfo=UTC)
    markup = preview_keyboard(make_post("awaiting_approval", when), CHANNEL, "Asia/Tashkent")
    texts = [b.text for b in buttons(markup)]
    assert "🕒 Подтвердить на 05.01 09:00" in texts


def test_keyboard_draft_with_past_time_has_no_at_button():
    past = datetime.now(UTC) - timedelta(hours=1)
    markup = preview_keyboard(make_post("draft", past), CHANNEL, "UTC")
    actions = [PreviewAction.unpack(b.callback_data).action for b in buttons(markup)]
    assert "at" not in actions


def test_keyboard_published_has_link():
    markup = preview_keyboard(make_post("published"), CHANNEL, "UTC", link="https://t.me/chan/5")
    assert any(b.url == "https://t.me/chan/5" for b in buttons(markup))


def test_keyboard_cancelled_has_no_actions():
    markup = preview_keyboard(make_post("cancelled"), CHANNEL, "UTC")
    actions = {PreviewAction.unpack(b.callback_data).action for b in buttons(markup)}
    assert actions == {"info"}


def test_status_text_failed_is_short():
    text = status_text(make_post("failed", error="x" * 500), "UTC")
    assert text.startswith("Не удалось опубликовать")
    assert len(text) <= 200


# ─── Защита от SSRF ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/a.png",
        "file:///etc/passwd",
        "http://127.0.0.1/a.png",
        "http://localhost:8030/a.png",
        "http://10.0.0.5/a.png",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/a.png",
    ],
)
async def test_ensure_public_host_rejects_internal(url):
    with pytest.raises(InvalidInputError):
        await ensure_public_host(url)


@pytest.mark.asyncio
async def test_ensure_public_host_accepts_public_ip():
    await ensure_public_host("https://1.1.1.1/a.png")

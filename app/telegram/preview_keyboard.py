"""
Кнопки под превью поста. Превью — точная копия поста, поэтому канал, время и
статус показываются на кнопках, а не в тексте.

В callback_data зашиты номер поста и ревизия: кнопка старой ревизии не сработает.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.enums.post_status import PostStatusEnum as S
from app.models.channel import Channel
from app.models.post import Post


class PreviewAction(CallbackData, prefix="pv"):
    # now — опубликовать сейчас, at — подтвердить на время, cancel, info — показать статус
    action: str
    post_id: int
    revision: int


def format_local(moment: datetime, timezone: str) -> str:
    return moment.astimezone(ZoneInfo(timezone)).strftime("%d.%m %H:%M")


def _button(text: str, action: str, post: Post) -> InlineKeyboardButton:
    data = PreviewAction(action=action, post_id=post.id, revision=post.revision).pack()
    return InlineKeyboardButton(text=text, callback_data=data)


def preview_keyboard(
    post: Post, channel: Channel, timezone: str, link: str | None = None
) -> InlineKeyboardMarkup:
    status = S(post.status)
    info = _button(f"📢 {channel.title} · ред. {post.revision}", "info", post)
    now = datetime.now(UTC)

    if status in (S.draft, S.awaiting_approval, S.failed):
        rows = [[info], [_button("✅ Опубликовать сейчас", "now", post)]]
        if post.publish_at is not None and post.publish_at > now:
            rows.append([_button(f"🕒 Подтвердить на {format_local(post.publish_at, timezone)}", "at", post)])
        rows.append([_button("❌ Отменить", "cancel", post)])
    elif status == S.scheduled:
        if post.publish_at is not None and post.publish_at > now:
            label = f"🕒 Выйдет {format_local(post.publish_at, timezone)}"
        else:
            label = "⏳ В очереди на публикацию"
        rows = [[info], [_button(label, "info", post)], [_button("❌ Отменить", "cancel", post)]]
    elif status == S.publishing:
        rows = [[info], [_button("⏳ Публикуется…", "info", post)]]
    elif status == S.published:
        published = [InlineKeyboardButton(text="✅ Опубликован — открыть", url=link)] if link else []
        rows = [[info], published or [_button("✅ Опубликован", "info", post)]]
    else:
        rows = [[info], [_button("❌ Отменён", "info", post)]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def status_text(post: Post, timezone: str) -> str:
    """Короткий статус для всплывающей подсказки по кнопке info (до 200 символов)."""
    status = S(post.status)
    when = format_local(post.publish_at, timezone) if post.publish_at else None
    text = {
        S.draft: "Черновик. Нажмите «Опубликовать» или «Подтвердить на время».",
        S.awaiting_approval: "Ждёт вашего подтверждения.",
        S.scheduled: f"Подтверждён, выйдет {when}." if when else "Подтверждён, в очереди.",
        S.publishing: "Публикуется прямо сейчас.",
        S.published: "Опубликован.",
        S.failed: f"Не удалось опубликовать: {post.error or 'неизвестная ошибка'}",
        S.cancelled: "Отменён.",
    }[status]
    return text[:200]

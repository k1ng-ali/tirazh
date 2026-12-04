"""Ссылки на сообщения в канале."""

from app.models.channel import Channel


def post_link(channel: Channel, telegram_message_id: int | None) -> str | None:
    """Публичная ссылка t.me/<username>/<id> или t.me/c/<id>/<id> для приватного канала."""
    if telegram_message_id is None:
        return None
    if channel.username:
        return f"https://t.me/{channel.username}/{telegram_message_id}"
    internal_id = str(channel.telegram_chat_id).removeprefix("-100")
    return f"https://t.me/c/{internal_id}/{telegram_message_id}"

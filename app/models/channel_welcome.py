"""
Приветствие новым подписчикам канала (SPEC 1.4). Одно на канал.

Бот отправляет его подписчику сразу после подписки как ephemeral-сообщение:
его видит только этот подписчик, в ленте канала, от имени канала.

- html: Rich HTML (как у rich-поста), включая <tg-button type="url">
- media: <img>/<video> из HTML по порядку: [{"kind", "url", "upload_id", "file_id"}]
- buttons: url-кнопки под сообщением, ряды: [[{"text", "url"}, ...], ...]
- enabled: выключенное приветствие хранится, но не отправляется
- author_user_id: кто настроил — ему превью и сообщения о проблемах
- sent_count: сколько приветствий доставлено
- last_error / error_notified_at: последняя ошибка отправки; автору пишем о ней
  один раз, после успешной отправки — снова
"""

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Column, ForeignKey, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class ChannelWelcome(Base):
    __tablename__ = "channel_welcomes"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    channel_id = Column(
        BigInteger, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    author_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    html = Column(Text, nullable=False)
    media = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    buttons = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    sent_count = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(Text, nullable=True)
    error_notified_at = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

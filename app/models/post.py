"""
Пост: черновик, очередь, опубликованный и сохранённый из канала.

- source: service (через сервис) / channel (channel_post) / import (переслан боту)
- status: статусная машина PostStatusEnum; для source=channel/import — сразу published
- format: text (обычное сообщение) или rich (Rich Message, SPEC 1.3)
- media: медиа поста (PostMedia, SPEC 1.2), грузится вместе с постом; у rich-поста —
  все <img>/<video> из HTML по порядку
- revision: растёт при каждой правке текста, медиа или времени
- approved_revision: какую ревизию подтвердил автор; publish разрешён, только если
  approved_revision == revision (SPEC 1.1, принцип 4)
- preview_message_id: сообщение-превью в личке автора, правится на месте
- attempts / error: попытки публикации планировщиком и последняя ошибка
"""

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship

from app.core.database import Base
from app.enums.post_format import PostFormatEnum
from app.enums.post_source import PostSourceEnum
from app.enums.post_status import PostStatusEnum
from app.models.media import PostMedia


class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (
        # Один пост канала — одна строка (upsert для channel_post / edited_channel_post)
        UniqueConstraint("channel_id", "telegram_message_id", name="uq_posts_channel_id_telegram_message_id"),
        # Выборка планировщика: status = scheduled AND publish_at <= now
        Index("ix_posts_status_publish_at", "status", "publish_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    channel_id = Column(BigInteger, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    author_user_id = Column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source = Column(
        String,
        nullable=False,
        default=PostSourceEnum.service.value,
        server_default=PostSourceEnum.service.value,
    )
    status = Column(
        String,
        nullable=False,
        default=PostStatusEnum.draft.value,
        server_default=PostStatusEnum.draft.value,
    )

    # ─── Содержимое ───────────────────────────────────────────────────────────
    text = Column(Text, nullable=False, default="", server_default="")
    parse_mode = Column(String, nullable=False, default="HTML", server_default="HTML")
    format = Column(
        String,
        nullable=False,
        default=PostFormatEnum.text.value,
        server_default=PostFormatEnum.text.value,
    )
    # selectin: медиа приходит любым запросом поста — ленивой загрузки в async нет
    media = relationship(
        PostMedia,
        order_by=PostMedia.position,
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # ─── Время ────────────────────────────────────────────────────────────────
    publish_at = Column(TIMESTAMP(timezone=True), nullable=True)
    published_at = Column(TIMESTAMP(timezone=True), nullable=True)

    # ─── Telegram ─────────────────────────────────────────────────────────────
    telegram_message_id = Column(BigInteger, nullable=True)
    preview_message_id = Column(BigInteger, nullable=True)

    # ─── Подтверждение ────────────────────────────────────────────────────────
    revision = Column(Integer, nullable=False, default=1, server_default="1")
    approved_revision = Column(Integer, nullable=True)
    approved_at = Column(TIMESTAMP(timezone=True), nullable=True)
    approved_by_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # ─── Публикация ───────────────────────────────────────────────────────────
    error = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

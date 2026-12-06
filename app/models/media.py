"""
Медиа постов и загрузки автора (SPEC 1.2, «Медиа»).

media_uploads — фото и видео, которые автор прислал боту в личку:
- file_id: годится для отправки ботом в любой чат, размер не ограничен
- width / height / duration / file_size: из сообщения Telegram, чтобы ИИ видел, что выбирает

post_media — медиа поста; пока у поста одно медиа (position = 0), таблица
рассчитана на альбомы и Rich Message:
- url: публичная ссылка, которую дал ИИ (сервис скачивает файл сам)
- upload_id: загрузка автора (url тогда пустой)
- file_id: после первой отправки в Telegram — дальше файл не загружается заново
"""

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)

from app.core.database import Base


class MediaUpload(Base):
    __tablename__ = "media_uploads"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String, nullable=False)
    file_id = Column(String, nullable=False)
    file_unique_id = Column(String, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    duration = Column(Integer, nullable=True)
    file_size = Column(BigInteger, nullable=True)
    mime_type = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class PostMedia(Base):
    __tablename__ = "post_media"
    __table_args__ = (
        UniqueConstraint("post_id", "position", name="uq_post_media_post_id_position"),
        CheckConstraint("url IS NOT NULL OR file_id IS NOT NULL", name="has_source"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    post_id = Column(BigInteger, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True)
    position = Column(Integer, nullable=False, default=0, server_default="0")
    kind = Column(String, nullable=False)
    url = Column(Text, nullable=True)
    upload_id = Column(
        BigInteger, ForeignKey("media_uploads.id", ondelete="SET NULL"), nullable=True, index=True
    )
    file_id = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

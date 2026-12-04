"""
Журнал событий поста: кто, что и когда сделал.

- user_id: NULL для действий системы (планировщик)
- type: PostEventTypeEnum
- payload: детали (старый/новый статус, ревизия, ошибка Telegram и т.п.)
"""

from sqlalchemy import TIMESTAMP, BigInteger, Column, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class PostEvent(Base):
    __tablename__ = "post_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    post_id = Column(BigInteger, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    type = Column(String, nullable=False, index=True)
    payload = Column(JSONB, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False, index=True)

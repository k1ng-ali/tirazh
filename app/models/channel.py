"""
Telegram-канал и права бота в нём.

- bot_status: последний статус бота из my_chat_member (administrator / left / kicked)
- bot_can_post / bot_can_edit: can_post_messages / can_edit_messages бота
"""

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Column, String, func

from app.core.database import Base


class Channel(Base):
    __tablename__ = "channels"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    telegram_chat_id = Column(BigInteger, nullable=False, unique=True)
    title = Column(String, nullable=False)
    username = Column(String, nullable=True)
    bot_status = Column(String, nullable=False)
    bot_can_post = Column(Boolean, nullable=False, default=False, server_default="false")
    bot_can_edit = Column(Boolean, nullable=False, default=False, server_default="false")
    added_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

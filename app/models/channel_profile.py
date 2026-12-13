"""
Профиль канала (стайлгайд для ИИ). Один на канал.

- rubrics: [{"name": "...", "description": "..."}]
- hashtags: ["#roadmap", ...]
- examples: тексты эталонных постов
- preferred_format: auto / text / rich — какой формат постов ИИ выбирает для канала
"""

from sqlalchemy import TIMESTAMP, BigInteger, Column, ForeignKey, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class ChannelProfile(Base):
    __tablename__ = "channel_profiles"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    channel_id = Column(
        BigInteger, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    language = Column(String, nullable=True)
    tone = Column(Text, nullable=True)
    rubrics = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    hashtags = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    rules = Column(Text, nullable=True)
    examples = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    preferred_format = Column(String, nullable=False, default="auto", server_default="auto")
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

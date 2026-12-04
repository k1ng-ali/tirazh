"""
Пользователь сервиса (автор).

- telegram_user_id: вход через Telegram Login, уникален
- timezone: IANA-таймзона; в БД время в UTC, в ответах ИИ — в этой таймзоне
- plan, is_allowed: задел под тарифы и открытую регистрацию (этапы 2–3)
- require_approval: публикация только после нажатия кнопки в боте (SPEC, принцип 3)
"""

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Column, String, func

from app.core.database import Base
from app.enums.plan import PlanEnum


class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    telegram_user_id = Column(BigInteger, nullable=False, unique=True)
    username = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    timezone = Column(String, nullable=False, default="UTC", server_default="UTC")
    language = Column(String, nullable=False, default="ru", server_default="ru")
    plan = Column(String, nullable=False, default=PlanEnum.free.value, server_default=PlanEnum.free.value)
    is_allowed = Column(Boolean, nullable=False, default=False, server_default="false")
    require_approval = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

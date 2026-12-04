"""
Связь пользователь ↔ канал (многие-ко-многим с первого дня).

- role: owner (добавил бота) / admin
- can_post: право автора публиковать, по последней проверке getChatMember
- verified_at: когда права последний раз подтверждены
- revoked_at: права пропали (бота убрали, автора разжаловали) — связь не удаляем
"""

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Column, ForeignKey, String, UniqueConstraint, func

from app.core.database import Base
from app.enums.channel import MemberRoleEnum


class ChannelMember(Base):
    __tablename__ = "channel_members"
    __table_args__ = (
        UniqueConstraint("user_id", "channel_id", name="uq_channel_members_user_id_channel_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_id = Column(BigInteger, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(
        String, nullable=False, default=MemberRoleEnum.admin.value, server_default=MemberRoleEnum.admin.value
    )
    can_post = Column(Boolean, nullable=False, default=False, server_default="false")
    verified_at = Column(TIMESTAMP(timezone=True), nullable=True)
    revoked_at = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

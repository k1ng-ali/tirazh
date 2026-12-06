"""
OAuth 2.1 для MCP-клиентов (SPEC: «Безопасность и авторизация»).

- oauth_clients: клиенты динамической регистрации (RFC 7591). Метаданные — как их
  вернул SDK, в JSONB.
- oauth_login_requests: запрос /authorize, ждущий входа через Telegram. В ссылке на
  страницу входа — случайный токен, в БД — его хэш.
- oauth_authorization_codes: одноразовые коды (PKCE), в БД только хэш.
- oauth_tokens: access и refresh. В БД только SHA-256 хэш. grant_id объединяет
  токены одной авторизации: отзыв одного отзывает всю цепочку.
"""

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.core.database import Base


class OAuthClient(Base):
    __tablename__ = "oauth_clients"

    client_id = Column(String(64), primary_key=True)
    # OAuthClientInformationFull.model_dump(mode="json")
    info = Column(JSONB, nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class OAuthLoginRequest(Base):
    __tablename__ = "oauth_login_requests"

    request_hash = Column(String(64), primary_key=True)
    client_id = Column(
        String(64), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"), nullable=False, index=True
    )
    # AuthorizationParams.model_dump(mode="json")
    params = Column(JSONB, nullable=False)
    expires_at = Column(TIMESTAMP(timezone=True), nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class OAuthAuthorizationCode(Base):
    __tablename__ = "oauth_authorization_codes"

    code_hash = Column(String(64), primary_key=True)
    client_id = Column(
        String(64), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    scopes = Column(JSONB, nullable=False)
    code_challenge = Column(String(128), nullable=False)
    redirect_uri = Column(Text, nullable=False)
    redirect_uri_provided_explicitly = Column(Boolean, nullable=False)
    resource = Column(Text, nullable=True)
    expires_at = Column(TIMESTAMP(timezone=True), nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class OAuthToken(Base):
    __tablename__ = "oauth_tokens"
    __table_args__ = (Index("ix_oauth_tokens_grant_id", "grant_id"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    # OAuthTokenKindEnum: access / refresh
    kind = Column(String(16), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    grant_id = Column(UUID(as_uuid=True), nullable=False)
    client_id = Column(
        String(64), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    scopes = Column(JSONB, nullable=False)
    resource = Column(Text, nullable=True)
    expires_at = Column(TIMESTAMP(timezone=True), nullable=False)
    revoked_at = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

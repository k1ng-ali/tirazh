"""
OAuth 2.1 authorization server для MCP-клиентов (SPEC: «Безопасность и авторизация»).

Эндпоинты /authorize, /token, /register, /revoke и discovery-метаданные отдаёт MCP
SDK; он же проверяет PKCE, redirect_uri и срок кода. Здесь — хранилище и вход:

1. /authorize → authorize(): запоминаем запрос, ведём на /oauth/login.
2. Пользователь входит через Telegram Login → complete_login(): allowlist,
   пользователь, одноразовый код → редирект на redirect_uri клиента.
3. /token → exchange_authorization_code(): access (1 час) + refresh (30 дней).
4. Обновление → ротация: старая пара отзывается, выдаётся новая в той же цепочке.

В БД только SHA-256 хэши кодов, токенов и ссылок входа. Пользователь, убранный из
allowlist, теряет доступ при следующем запросе: токен перестаёт проходить проверку.
"""

import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import InvalidInputError
from app.enums.oauth import OAuthTokenKindEnum as Kind
from app.models.oauth import OAuthToken as OAuthTokenRow
from app.repositories.oauth_repo import OAuthRepository
from app.repositories.user_repo import UserRepository
from app.schemas.telegram import TelegramUserIn
from app.services.user_service import is_telegram_id_allowed

logger = logging.getLogger(__name__)

LOGIN_REQUEST_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=5)
ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=30)

LOGIN_EXPIRED_HINT = "Start connecting again from your AI client."


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_secret() -> str:
    # 256 бит энтропии (RFC 6749 §10.10 требует не меньше 128)
    return secrets.token_urlsafe(32)


def utcnow() -> datetime:
    return datetime.now(UTC)


def resource_url() -> str:
    return f"{settings.PUBLIC_BASE_URL}/mcp"


class OAuthProvider:
    """OAuthAuthorizationServerProvider из MCP SDK поверх PostgreSQL."""

    def __init__(self, session_factory: Callable[[], AsyncSession]):
        # SDK вызывает провайдер вне запроса FastAPI — сессию открываем сами
        self.session_factory = session_factory

    # ─── Клиенты (RFC 7591) ───────────────────────────────────────────────────

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        async with self.session_factory() as db:
            row = await OAuthRepository(db=db).get_client(client_id)
            return OAuthClientInformationFull.model_validate(row.info) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        async with self.session_factory() as db:
            await OAuthRepository(db=db).add_client(
                client_info.client_id, client_info.model_dump(mode="json")
            )
            await db.commit()
        logger.info("OAuth client registered: %s (%s)", client_info.client_id, client_info.client_name)

    # ─── Авторизация ──────────────────────────────────────────────────────────

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """Запомнить запрос и отправить пользователя на страницу входа через Telegram."""
        if not settings.PUBLIC_BASE_URL:
            raise AuthorizeError("server_error", "PUBLIC_BASE_URL is not configured")
        token = new_secret()
        async with self.session_factory() as db:
            await OAuthRepository(db=db).add_login_request(
                request_hash=hash_secret(token),
                client_id=client.client_id,
                params=params.model_dump(mode="json"),
                expires_at=utcnow() + LOGIN_REQUEST_TTL,
            )
            await db.commit()
        return f"{settings.PUBLIC_BASE_URL}/oauth/login?request={token}"

    async def check_login_request(self, token: str) -> str:
        """Ссылка входа ещё действует? Возвращает имя клиента для страницы входа."""
        async with self.session_factory() as db:
            repo = OAuthRepository(db=db)
            request = await repo.get_login_request(hash_secret(token))
            if request is None or request.expires_at <= utcnow():
                raise InvalidInputError("This sign-in link has expired", hint=LOGIN_EXPIRED_HINT)
            client = await repo.get_client(request.client_id)
            return (client.info.get("client_name") if client else None) or "MCP client"

    async def complete_login(self, token: str, tg_user: TelegramUserIn) -> str:
        """
        Пользователь вошёл через Telegram. Возвращает URL редиректа к клиенту:
        с кодом или с error=access_denied, если Telegram ID не в allowlist.
        """
        async with self.session_factory() as db:
            repo = OAuthRepository(db=db)
            request = await repo.pop_login_request(hash_secret(token))
            if request is None or request.expires_at <= utcnow():
                await db.commit()
                raise InvalidInputError("This sign-in link has expired", hint=LOGIN_EXPIRED_HINT)
            params = AuthorizationParams.model_validate(request.params)
            redirect_uri = str(params.redirect_uri)

            allowed = is_telegram_id_allowed(tg_user.telegram_user_id)
            user = await UserRepository(db=db).upsert_from_telegram(
                telegram_user_id=tg_user.telegram_user_id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                is_allowed=allowed,
                timezone=settings.DEFAULT_TIMEZONE,
            )
            if not allowed:
                await db.commit()
                logger.info("OAuth login denied: telegram user %s not in allowlist", tg_user.telegram_user_id)
                return construct_redirect_uri(
                    redirect_uri,
                    error="access_denied",
                    error_description="Access to Tirazh is limited during private beta",
                    state=params.state,
                    iss=settings.PUBLIC_BASE_URL,
                )

            code = new_secret()
            await repo.add_code(
                code_hash=hash_secret(code),
                client_id=request.client_id,
                user_id=user.id,
                scopes=params.scopes or [],
                code_challenge=params.code_challenge,
                redirect_uri=redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource,
                expires_at=utcnow() + CODE_TTL,
            )
            await db.commit()
        logger.info("OAuth login: user %s, client %s", user.id, request.client_id)
        return construct_redirect_uri(
            redirect_uri, code=code, state=params.state, iss=settings.PUBLIC_BASE_URL
        )

    # ─── Код → токены ─────────────────────────────────────────────────────────

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        async with self.session_factory() as db:
            row = await OAuthRepository(db=db).get_code(hash_secret(authorization_code))
        if row is None or row.client_id != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row.scopes,
            expires_at=row.expires_at.timestamp(),
            client_id=row.client_id,
            code_challenge=row.code_challenge,
            redirect_uri=AnyUrl(row.redirect_uri),
            redirect_uri_provided_explicitly=row.redirect_uri_provided_explicitly,
            resource=row.resource,
            subject=str(row.user_id),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        async with self.session_factory() as db:
            repo = OAuthRepository(db=db)
            # Код одноразовый: удаляем до выдачи токенов
            row = await repo.pop_code(hash_secret(authorization_code.code))
            if row is None:
                await db.commit()
                raise TokenError("invalid_grant", "authorization code was already used")
            tokens = await self._issue(
                repo, uuid.uuid4(), client.client_id, row.user_id, row.scopes, row.resource
            )
            await db.commit()
            return tokens

    # ─── Refresh ──────────────────────────────────────────────────────────────

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        async with self.session_factory() as db:
            found = await OAuthRepository(db=db).get_token(hash_secret(refresh_token), Kind.refresh.value)
        if found is None:
            return None
        row, user = found
        if not self._usable(row, user) or row.client_id != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row.client_id,
            scopes=row.scopes,
            expires_at=int(row.expires_at.timestamp()),
            resource=row.resource,
            subject=str(row.user_id),
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        async with self.session_factory() as db:
            repo = OAuthRepository(db=db)
            found = await repo.get_token(hash_secret(refresh_token.token), Kind.refresh.value)
            if found is None or found[0].revoked_at is not None:
                raise TokenError("invalid_grant", "refresh token is no longer valid")
            row, _ = found
            # Ротация: вся старая цепочка отзывается, новая пара — в той же цепочке
            await repo.revoke_grant(row.grant_id, utcnow())
            tokens = await self._issue(
                repo, row.grant_id, client.client_id, row.user_id, scopes or row.scopes, row.resource
            )
            await db.commit()
            return tokens

    # ─── Проверка access-токена ───────────────────────────────────────────────

    async def load_access_token(self, token: str) -> AccessToken | None:
        async with self.session_factory() as db:
            found = await OAuthRepository(db=db).get_token(hash_secret(token), Kind.access.value)
        if found is None:
            return None
        row, user = found
        if not self._usable(row, user):
            return None
        # Токен, выданный для другого ресурса (RFC 8707), здесь не принимаем
        if row.resource and row.resource.rstrip("/") != resource_url():
            return None
        return AccessToken(
            token=token,
            client_id=row.client_id,
            scopes=row.scopes,
            expires_at=int(row.expires_at.timestamp()),
            resource=row.resource,
            subject=str(row.user_id),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        kind = Kind.refresh if isinstance(token, RefreshToken) else Kind.access
        async with self.session_factory() as db:
            repo = OAuthRepository(db=db)
            found = await repo.get_token(hash_secret(token.token), kind.value)
            if found is not None:
                await repo.revoke_grant(found[0].grant_id, utcnow())
                await db.commit()

    # ─── Внутреннее ───────────────────────────────────────────────────────────

    @staticmethod
    def _usable(row: OAuthTokenRow, user) -> bool:
        return (
            row.revoked_at is None
            and row.expires_at > utcnow()
            and is_telegram_id_allowed(user.telegram_user_id)
        )

    @staticmethod
    async def _issue(
        repo: OAuthRepository,
        grant_id: uuid.UUID,
        client_id: str,
        user_id: int,
        scopes: list[str],
        resource: str | None,
    ) -> OAuthToken:
        access, refresh = new_secret(), new_secret()
        now = utcnow()
        common = dict(
            grant_id=grant_id, client_id=client_id, user_id=user_id, scopes=scopes, resource=resource
        )
        await repo.add_token(
            kind=Kind.access.value,
            token_hash=hash_secret(access),
            expires_at=now + ACCESS_TOKEN_TTL,
            **common,
        )
        await repo.add_token(
            kind=Kind.refresh.value,
            token_hash=hash_secret(refresh),
            expires_at=now + REFRESH_TOKEN_TTL,
            **common,
        )
        return OAuthToken(
            access_token=access,
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(scopes) or None,
            refresh_token=refresh,
        )

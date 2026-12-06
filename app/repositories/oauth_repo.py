"""Хранилище OAuth. Секреты (коды, токены, ссылки входа) ищутся только по хэшу."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select, update

from app.models.oauth import OAuthAuthorizationCode, OAuthClient, OAuthLoginRequest, OAuthToken
from app.models.user import User
from app.repositories.base_repo import BaseRepository


class OAuthRepository(BaseRepository):

    # ─── Клиенты ──────────────────────────────────────────────────────────────

    async def get_client(self, client_id: str) -> OAuthClient | None:
        return await self.db.get(OAuthClient, client_id)

    async def add_client(self, client_id: str, info: dict) -> None:
        self.db.add(OAuthClient(client_id=client_id, info=info))
        await self.db.flush()

    # ─── Запросы входа ────────────────────────────────────────────────────────

    async def add_login_request(
        self, request_hash: str, client_id: str, params: dict, expires_at: datetime
    ) -> None:
        self.db.add(
            OAuthLoginRequest(
                request_hash=request_hash, client_id=client_id, params=params, expires_at=expires_at
            )
        )
        await self.db.flush()

    async def get_login_request(self, request_hash: str) -> OAuthLoginRequest | None:
        return await self.db.get(OAuthLoginRequest, request_hash)

    async def pop_login_request(self, request_hash: str) -> OAuthLoginRequest | None:
        """Забрать запрос один раз: второй вход по той же ссылке не сработает."""
        result = await self.db.execute(
            delete(OAuthLoginRequest)
            .where(OAuthLoginRequest.request_hash == request_hash)
            .returning(OAuthLoginRequest)
        )
        return result.scalar_one_or_none()

    # ─── Коды ─────────────────────────────────────────────────────────────────

    async def add_code(self, **values) -> None:
        self.db.add(OAuthAuthorizationCode(**values))
        await self.db.flush()

    async def get_code(self, code_hash: str) -> OAuthAuthorizationCode | None:
        return await self.db.get(OAuthAuthorizationCode, code_hash)

    async def pop_code(self, code_hash: str) -> OAuthAuthorizationCode | None:
        result = await self.db.execute(
            delete(OAuthAuthorizationCode)
            .where(OAuthAuthorizationCode.code_hash == code_hash)
            .returning(OAuthAuthorizationCode)
        )
        return result.scalar_one_or_none()

    # ─── Токены ───────────────────────────────────────────────────────────────

    async def add_token(self, **values) -> None:
        self.db.add(OAuthToken(**values))
        await self.db.flush()

    async def get_token(self, token_hash: str, kind: str) -> tuple[OAuthToken, User] | None:
        result = await self.db.execute(
            select(OAuthToken, User)
            .join(User, User.id == OAuthToken.user_id)
            .where(OAuthToken.token_hash == token_hash, OAuthToken.kind == kind)
        )
        row = result.first()
        return (row[0], row[1]) if row else None

    async def revoke_grant(self, grant_id: UUID, now: datetime) -> None:
        await self.db.execute(
            update(OAuthToken)
            .where(OAuthToken.grant_id == grant_id, OAuthToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )

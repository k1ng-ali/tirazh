"""
Вход через Telegram по OpenID Connect (https://core.telegram.org/widgets/login).

1. Страница входа ведёт на https://oauth.telegram.org/auth с client_id,
   redirect_uri, scope «openid profile», state и PKCE (S256).
2. Telegram возвращает на redirect_uri ?code=…&state=….
3. Сервер меняет код на токены в /token (Basic: client_id:client_secret) и
   проверяет id_token: подпись по JWKS Telegram, iss, aud = client_id, exp.
   Telegram ID пользователя — claim «id».

Client ID и Secret — из BotFather → бот → Login Widget. Там же в «Redirect URIs»
должен быть зарегистрирован {PUBLIC_BASE_URL}/oauth/telegram.

PKCE verifier нигде не храним: он выводится из токена запроса входа через HMAC
с client_secret — знает его только сервер.
"""

import base64
import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import aiohttp
import jwt

from app.core.errors import InvalidInputError
from app.schemas.telegram import TelegramUserIn

logger = logging.getLogger(__name__)

ISSUER = "https://oauth.telegram.org"
AUTHORIZE_URL = f"{ISSUER}/auth"
TOKEN_URL = f"{ISSUER}/token"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
SCOPE = "openid profile"
# Алгоритмы, которые можно выбрать в BotFather (Login Widget → Advanced)
ALGORITHMS = ["RS256", "ES256", "EdDSA", "ES256K"]
JWKS_TTL_SECONDS = 3600
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class TelegramOidcClient:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self._jwks: jwt.PyJWKSet | None = None
        self._jwks_loaded_at = 0.0

    # ─── Шаг 1: ссылка на Telegram ────────────────────────────────────────────

    def code_verifier(self, state: str) -> str:
        digest = hmac.new(self.client_secret.encode(), b"pkce:" + state.encode(), hashlib.sha256).digest()
        return _b64url(digest)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        challenge = _b64url(hashlib.sha256(self.code_verifier(state).encode()).digest())
        query = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    # ─── Шаг 3: код → id_token → пользователь ─────────────────────────────────

    async def login(self, code: str, state: str, redirect_uri: str) -> TelegramUserIn:
        """InvalidInputError — Telegram не подтвердил вход (код, подпись, срок) или недоступен."""
        try:
            id_token = await self._exchange_code(code, state, redirect_uri)
            return await self.verify_id_token(id_token)
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Telegram OIDC request failed: %r", exc)
            raise InvalidInputError("Telegram is unavailable, try again") from None

    async def _exchange_code(self, code: str, state: str, redirect_uri: str) -> str:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.client_id,
            "code_verifier": self.code_verifier(state),
        }
        status, payload = await self._post_form(TOKEN_URL, form)
        id_token = payload.get("id_token") if isinstance(payload, dict) else None
        if status != 200 or not id_token:
            error = payload.get("error") if isinstance(payload, dict) else None
            logger.warning("Telegram token exchange failed: status=%s error=%s", status, error)
            raise InvalidInputError("Telegram did not confirm the sign-in")
        return id_token

    async def verify_id_token(self, id_token: str) -> TelegramUserIn:
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
            key = await self._signing_key(kid)
            claims = jwt.decode(
                id_token,
                key=key,
                algorithms=ALGORITHMS,
                audience=self.client_id,
                issuer=ISSUER,
                options={"require": ["exp", "iat", "iss", "aud"]},
                leeway=30,
            )
            telegram_user_id = int(claims["id"])
        except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
            logger.warning("Telegram id_token rejected: %s", exc)
            raise InvalidInputError("Telegram sign-in token is invalid") from None
        return TelegramUserIn(
            telegram_user_id=telegram_user_id,
            username=claims.get("preferred_username"),
            first_name=claims.get("given_name") or claims.get("name"),
        )

    async def _signing_key(self, kid: str | None) -> jwt.PyJWK:
        jwks = await self._load_jwks()
        key = self._find_key(jwks, kid)
        if key is None:
            # Telegram мог сменить ключи — перечитываем один раз
            key = self._find_key(await self._load_jwks(force=True), kid)
        if key is None:
            raise jwt.InvalidKeyError(f"Unknown signing key {kid!r}")
        return key

    @staticmethod
    def _find_key(jwks: jwt.PyJWKSet, kid: str | None) -> jwt.PyJWK | None:
        keys = jwks.keys
        if kid is None:
            return keys[0] if len(keys) == 1 else None
        return next((key for key in keys if key.key_id == kid), None)

    async def _load_jwks(self, force: bool = False) -> jwt.PyJWKSet:
        fresh = time.monotonic() - self._jwks_loaded_at < JWKS_TTL_SECONDS
        if self._jwks is None or force or not fresh:
            self._jwks = jwt.PyJWKSet.from_dict(await self._get_json(JWKS_URL))
            self._jwks_loaded_at = time.monotonic()
        return self._jwks

    # ─── HTTP (тесты подменяют) ───────────────────────────────────────────────

    async def _post_form(self, url: str, form: dict) -> tuple[int, dict]:
        auth = aiohttp.BasicAuth(self.client_id, self.client_secret)
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            async with session.post(url, data=form, auth=auth) as response:
                try:
                    payload = await response.json(content_type=None)
                except ValueError:
                    payload = {}
                return response.status, payload

    async def _get_json(self, url: str) -> dict:
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.json(content_type=None)

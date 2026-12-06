"""
OAuth 2.1 целиком: SDK-эндпоинты (discovery, DCR, /authorize, /token) поверх нашего
OAuthProvider, страница входа, ротация refresh, отзыв по allowlist.
"""

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from mcp.server.auth.provider import AuthorizationParams
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import oauth as oauth_routes
from app.core.config import settings
from app.core.errors import InvalidInputError
from app.mcp_server import context
from app.models import OAuthToken
from app.schemas.telegram import TelegramUserIn
from app.services.oauth_service import OAuthProvider, hash_secret
from tests.db.test_post_service import OTHER_TG, OWNER_TG, setup_env  # noqa: F401
from tests.unit.test_login_widget import fresh_fields, signed

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

BASE = "http://127.0.0.1:8030"
REDIRECT = "http://localhost:6274/oauth/callback"
BOT_TOKEN = "123456:TEST-token"


@pytest_asyncio.fixture
async def provider(db, migrated_db_url, monkeypatch):
    engine = create_async_engine(migrated_db_url)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(context, "session_factory", factory)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", BASE)
    monkeypatch.setattr(settings, "BOT_TOKEN", BOT_TOKEN)
    yield OAuthProvider(session_factory=lambda: context.session_factory())
    await engine.dispose()


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def make_server(provider: OAuthProvider) -> MCPServer:
    server = MCPServer(
        name="tirazh-test",
        auth=AuthSettings(
            issuer_url=BASE,
            resource_server_url=f"{BASE}/mcp",
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
        ),
        auth_server_provider=provider,
    )

    @server.tool()
    def whoami() -> str:
        return str(context.current_user_id())

    return server


async def register(provider: OAuthProvider) -> OAuthClientInformationFull:
    client = OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[AnyUrl(REDIRECT)],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        client_name="Test client",
    )
    await provider.register_client(client)
    return client


async def login_request(provider: OAuthProvider, client, challenge: str = "x" * 43) -> str:
    url = await provider.authorize(
        client,
        AuthorizationParams(
            state="st",
            scopes=None,
            code_challenge=challenge,
            redirect_uri=AnyUrl(REDIRECT),
            redirect_uri_provided_explicitly=True,
            resource=f"{BASE}/mcp",
        ),
    )
    assert url.startswith(f"{BASE}/oauth/login?request=")
    return parse_qs(urlparse(url).query)["request"][0]


# ─── Полный поток через эндпоинты SDK ─────────────────────────────────────────


async def test_full_oauth_flow_and_protected_mcp(provider):
    server = make_server(provider)
    app = server.streamable_http_app(streamable_http_path="/mcp")
    transport = httpx.ASGITransport(app=app)
    async with server.session_manager.run(), httpx.AsyncClient(transport=transport, base_url=BASE) as http:
        # Без токена — 401 со ссылкой на метаданные ресурса
        response = await http.post("/mcp", json={})
        assert response.status_code == 401
        assert "oauth-protected-resource" in response.headers["www-authenticate"]

        metadata = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
        assert metadata["authorization_servers"] == [f"{BASE}/"] or metadata["authorization_servers"] == [
            BASE
        ]
        server_meta = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert server_meta["code_challenge_methods_supported"] == ["S256"]

        # Динамическая регистрация клиента
        registered = await http.post(
            "/register",
            json={
                "redirect_uris": [REDIRECT],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "client_name": "Inspector",
            },
        )
        assert registered.status_code == 201, registered.text
        client_id = registered.json()["client_id"]

        # /authorize → наша страница входа
        verifier, challenge = pkce()
        authorize = await http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "abc",
                "resource": f"{BASE}/mcp",
            },
        )
        assert authorize.status_code == 302
        request_token = parse_qs(urlparse(authorize.headers["location"]).query)["request"][0]

        # Вход через Telegram → редирект к клиенту с кодом
        redirect = await provider.complete_login(request_token, TelegramUserIn(telegram_user_id=OWNER_TG))
        query = parse_qs(urlparse(redirect).query)
        assert redirect.startswith(REDIRECT)
        assert query["state"] == ["abc"] and query["iss"] == [BASE]
        code = query["code"][0]

        token_form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": f"{BASE}/mcp",
        }
        tokens = await http.post("/token", data=token_form)
        assert tokens.status_code == 200, tokens.text
        access = tokens.json()["access_token"]
        refresh = tokens.json()["refresh_token"]
        assert tokens.json()["expires_in"] == 3600

        # Код одноразовый
        assert (await http.post("/token", data=token_form)).status_code == 400

        # С токеном /mcp пускает
        initialize = await http.post(
            "/mcp",
            headers={"Authorization": f"Bearer {access}", "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        assert initialize.status_code == 200, initialize.text

        # Ротация refresh: старая пара больше не работает
        rotated = await http.post(
            "/token", data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id}
        )
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["access_token"] != access
        assert await provider.load_access_token(access) is None
        assert await provider.load_access_token(rotated.json()["access_token"]) is not None
        reused = await http.post(
            "/token", data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id}
        )
        assert reused.status_code == 400


async def test_wrong_pkce_verifier_rejected(provider):
    server = make_server(provider)
    client = await register(provider)
    _, challenge = pkce()
    token = await login_request(provider, client, challenge)
    code = parse_qs(
        urlparse(await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))).query
    )["code"][0]
    app = server.streamable_http_app(streamable_http_path="/mcp")
    async with (
        server.session_manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http,
    ):
        response = await http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT,
                "client_id": client.client_id,
                "code_verifier": pkce()[0],
            },
        )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# ─── Провайдер ────────────────────────────────────────────────────────────────


async def test_tokens_stored_only_as_hashes(provider, db):
    client = await register(provider)
    _, challenge = pkce()
    token = await login_request(provider, client, challenge)
    code = parse_qs(
        urlparse(await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))).query
    )["code"][0]
    loaded = await provider.load_authorization_code(client, code)
    issued = await provider.exchange_authorization_code(client, loaded)

    hashes = set((await db.execute(select(OAuthToken.token_hash))).scalars())
    assert hashes == {hash_secret(issued.access_token), hash_secret(issued.refresh_token)}
    assert issued.access_token not in hashes


async def test_user_outside_allowlist_gets_access_denied(provider, monkeypatch):
    client = await register(provider)
    token = await login_request(provider, client)
    redirect = await provider.complete_login(token, TelegramUserIn(telegram_user_id=4242))
    query = parse_qs(urlparse(redirect).query)
    assert query["error"] == ["access_denied"] and "code" not in query


async def test_login_link_is_single_use(provider):
    client = await register(provider)
    token = await login_request(provider, client)
    await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))
    with pytest.raises(InvalidInputError):
        await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))


async def test_removed_from_allowlist_loses_access(provider, monkeypatch):
    client = await register(provider)
    token = await login_request(provider, client)
    code = parse_qs(
        urlparse(await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))).query
    )["code"][0]
    issued = await provider.exchange_authorization_code(
        client, await provider.load_authorization_code(client, code)
    )
    access = await provider.load_access_token(issued.access_token)
    assert access is not None and access.subject

    monkeypatch.setattr(settings, "ALLOWED_TELEGRAM_IDS", str(OTHER_TG))
    assert await provider.load_access_token(issued.access_token) is None
    assert await provider.load_refresh_token(client, issued.refresh_token) is None


async def test_revoke_kills_whole_grant(provider):
    client = await register(provider)
    token = await login_request(provider, client)
    code = parse_qs(
        urlparse(await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))).query
    )["code"][0]
    issued = await provider.exchange_authorization_code(
        client, await provider.load_authorization_code(client, code)
    )
    await provider.revoke_token(await provider.load_access_token(issued.access_token))
    assert await provider.load_refresh_token(client, issued.refresh_token) is None


async def test_code_of_other_client_not_loaded(provider):
    client = await register(provider)
    token = await login_request(provider, client)
    code = parse_qs(
        urlparse(await provider.complete_login(token, TelegramUserIn(telegram_user_id=OWNER_TG))).query
    )["code"][0]
    other = client.model_copy(update={"client_id": "client-2"})
    assert await provider.load_authorization_code(other, code) is None


# ─── Страница входа ───────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def login_http(provider):
    oauth_routes.init_oauth_routes(provider)
    app = FastAPI()
    app.include_router(oauth_routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
        yield http


async def test_login_page_shows_client_and_dev_button(provider, login_http, monkeypatch):
    monkeypatch.setattr(settings, "DEV_MODE", True)
    monkeypatch.setattr(settings, "MCP_DEV_TELEGRAM_ID", OWNER_TG)
    token = await login_request(provider, await register(provider))
    page = await login_http.get("/oauth/login", params={"request": token})
    assert page.status_code == 200
    assert "Test client" in page.text and "dev-пользователь" in page.text


async def test_login_page_without_dev_mode_has_no_dev_button(provider, login_http, monkeypatch):
    monkeypatch.setattr(settings, "DEV_MODE", False)
    token = await login_request(provider, await register(provider))
    page = await login_http.get("/oauth/login", params={"request": token})
    assert "dev-пользователь" not in page.text
    response = await login_http.post("/oauth/dev-login", data={"request": token})
    assert response.status_code == 400


async def test_expired_login_link_page(login_http):
    page = await login_http.get("/oauth/login", params={"request": "nope"})
    assert page.status_code == 400 and "устарела" in page.text


async def test_dev_login_redirects_with_code(provider, login_http, monkeypatch):
    monkeypatch.setattr(settings, "DEV_MODE", True)
    monkeypatch.setattr(settings, "MCP_DEV_TELEGRAM_ID", OWNER_TG)
    token = await login_request(provider, await register(provider))
    response = await login_http.post("/oauth/dev-login", data={"request": token})
    assert response.status_code == 302
    assert "code=" in response.headers["location"]


async def test_telegram_callback_checks_signature(provider, login_http):
    token = await login_request(provider, await register(provider))
    good = signed(fresh_fields(id=str(OWNER_TG)), BOT_TOKEN)
    response = await login_http.get("/oauth/telegram", params={**good, "request": token})
    assert response.status_code == 302 and "code=" in response.headers["location"]

    token = await login_request(provider, await register_second(provider))
    forged = {**good, "id": str(OTHER_TG)}
    response = await login_http.get("/oauth/telegram", params={**forged, "request": token})
    assert response.status_code == 400


async def register_second(provider: OAuthProvider) -> OAuthClientInformationFull:
    client = OAuthClientInformationFull(
        client_id="client-2", redirect_uris=[AnyUrl(REDIRECT)], token_endpoint_auth_method="none"
    )
    await provider.register_client(client)
    return client


# ─── Вход через Telegram OpenID Connect ───────────────────────────────────────


@pytest_asyncio.fixture
async def oidc(monkeypatch):
    from tests.unit.test_oidc import CLIENT_ID, SECRET, FakeOidc

    monkeypatch.setattr(settings, "TELEGRAM_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "TELEGRAM_CLIENT_SECRET", SECRET)
    client = FakeOidc()
    monkeypatch.setattr(oauth_routes, "_oidc", client)
    return client


async def test_login_page_links_to_telegram_oidc(provider, login_http, oidc):
    token = await login_request(provider, await register(provider))
    page = await login_http.get("/oauth/login", params={"request": token})
    assert "https://oauth.telegram.org/auth?" in page.text
    assert "Войти через Telegram" in page.text and "telegram-widget.js" not in page.text


async def test_oidc_callback_logs_in(provider, login_http, oidc):
    from tests.unit.test_oidc import make_token

    oidc.token_response = (200, {"id_token": make_token(id=OWNER_TG)})
    token = await login_request(provider, await register(provider))
    response = await login_http.get("/oauth/telegram", params={"code": "c1", "state": token})
    assert response.status_code == 302 and "code=" in response.headers["location"]
    assert oidc.posted[0]["redirect_uri"] == f"{BASE}/oauth/telegram"


async def test_oidc_callback_rejects_bad_token_and_stale_state(provider, login_http, oidc):
    from tests.unit.test_oidc import OTHER_KEY, make_token

    oidc.token_response = (200, {"id_token": make_token(key=OTHER_KEY, id=OWNER_TG)})
    token = await login_request(provider, await register(provider))
    response = await login_http.get("/oauth/telegram", params={"code": "c1", "state": token})
    assert response.status_code == 400

    response = await login_http.get("/oauth/telegram", params={"code": "c1", "state": "stale"})
    assert response.status_code == 400 and "устарела" in response.text


async def test_oidc_callback_user_cancelled(provider, login_http, oidc):
    token = await login_request(provider, await register(provider))
    response = await login_http.get("/oauth/telegram", params={"error": "access_denied", "state": token})
    assert response.status_code == 400 and oidc.posted == []

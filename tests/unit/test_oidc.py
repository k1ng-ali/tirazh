import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.errors import InvalidInputError
from app.telegram.oidc import ISSUER, TelegramOidcClient

CLIENT_ID = "9295413814"
SECRET = "test-client-secret"
REDIRECT = "https://tirazh.example.com/oauth/telegram"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks_of(key, kid: str = "k1") -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {"keys": [{**jwk, "kid": kid, "use": "sig", "alg": "RS256"}]}


def make_token(key=PRIVATE_KEY, kid: str = "k1", **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "abc",
        "iat": now,
        "exp": now + 300,
        "id": 1001,
        "name": "Ali K",
        "given_name": "Ali",
        "preferred_username": "ali",
        **overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


class FakeOidc(TelegramOidcClient):
    def __init__(self, token_response=(200, None), jwks=None):
        super().__init__(CLIENT_ID, SECRET)
        self.token_response = token_response
        self.jwks = jwks or jwks_of(PRIVATE_KEY)
        self.posted: list[dict] = []
        self.jwks_fetches = 0

    async def _post_form(self, url, form):
        self.posted.append(form)
        status, payload = self.token_response
        return status, payload if payload is not None else {"id_token": make_token()}

    async def _get_json(self, url):
        self.jwks_fetches += 1
        return self.jwks


def test_authorize_url_has_pkce_and_state():
    client = TelegramOidcClient(CLIENT_ID, SECRET)
    query = parse_qs(urlparse(client.authorize_url(state="req-1", redirect_uri=REDIRECT)).query)
    assert query["client_id"] == [CLIENT_ID] and query["redirect_uri"] == [REDIRECT]
    assert query["scope"] == ["openid profile"] and query["state"] == ["req-1"]
    verifier = client.code_verifier("req-1")
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert query["code_challenge"] == [expected] and query["code_challenge_method"] == ["S256"]


def test_code_verifier_depends_on_state_and_secret():
    a = TelegramOidcClient(CLIENT_ID, SECRET)
    assert a.code_verifier("x") == a.code_verifier("x") != a.code_verifier("y")
    assert TelegramOidcClient(CLIENT_ID, "other").code_verifier("x") != a.code_verifier("x")
    assert 43 <= len(a.code_verifier("x")) <= 128


@pytest.mark.asyncio
async def test_login_exchanges_code_and_reads_user():
    client = FakeOidc()
    user = await client.login(code="c1", state="req-1", redirect_uri=REDIRECT)
    assert user.telegram_user_id == 1001 and user.username == "ali" and user.first_name == "Ali"
    form = client.posted[0]
    assert form["code"] == "c1" and form["code_verifier"] == client.code_verifier("req-1")
    assert form["redirect_uri"] == REDIRECT and form["grant_type"] == "authorization_code"


@pytest.mark.asyncio
async def test_login_rejects_failed_exchange():
    client = FakeOidc(token_response=(400, {"error": "invalid_grant"}))
    with pytest.raises(InvalidInputError):
        await client.login(code="bad", state="req-1", redirect_uri=REDIRECT)


@pytest.mark.parametrize(
    "token",
    [
        make_token(key=OTHER_KEY),
        make_token(aud="123"),
        make_token(iss="https://evil.example"),
        make_token(exp=int(time.time()) - 3600),
        make_token(id=None),
        make_token(kid="unknown"),
    ],
    ids=["foreign-key", "wrong-aud", "wrong-iss", "expired", "no-id", "unknown-kid"],
)
@pytest.mark.asyncio
async def test_verify_id_token_rejects(token):
    with pytest.raises(InvalidInputError):
        await FakeOidc().verify_id_token(token)


@pytest.mark.asyncio
async def test_jwks_cached_and_refetched_on_unknown_kid():
    client = FakeOidc()
    await client.verify_id_token(make_token())
    await client.verify_id_token(make_token())
    assert client.jwks_fetches == 1
    # Telegram сменил ключ: неизвестный kid → один повторный запрос JWKS
    client.jwks = jwks_of(OTHER_KEY, kid="k2")
    user = await client.verify_id_token(make_token(key=OTHER_KEY, kid="k2"))
    assert user.telegram_user_id == 1001 and client.jwks_fetches == 2

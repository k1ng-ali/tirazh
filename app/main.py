from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.telegram_webhook import router as webhook_router
from app.api.telegram_webhook import webhook_lifespan
from app.core.config import settings
from app.core.database import get_db
from app.core.errors import (
    ConflictError,
    DomainError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
)
from app.core.logging import setup_logging

setup_logging("api")

DEV_MODE = settings.DEV_MODE

# /mcp и OAuth работают, когда известен публичный адрес (issuer OAuth) и есть бот
MCP_ENABLED = bool(settings.PUBLIC_BASE_URL and settings.BOT_TOKEN)


def transport_security():
    """Защита от DNS rebinding: Host только наш домен (и localhost для разработки)."""
    from mcp.server.transport_security import TransportSecuritySettings

    public = urlparse(settings.PUBLIC_BASE_URL)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[public.netloc, "127.0.0.1:*", "localhost:*"],
        allowed_origins=[f"{public.scheme}://{public.netloc}", "http://127.0.0.1:*", "http://localhost:*"],
    )


if MCP_ENABLED:
    from app.api.oauth import init_oauth_routes
    from app.api.oauth import router as oauth_router
    from app.mcp_server.server import mcp, oauth_provider

    init_oauth_routes(oauth_provider)
    # Создаёт session_manager; приложение монтируется в конце файла. Внутри — /mcp,
    # /authorize, /token, /register, /revoke и /.well-known/* (MCP SDK)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=transport_security())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        if MCP_ENABLED:
            await stack.enter_async_context(mcp.session_manager.run())
        if settings.webhook_enabled:
            await stack.enter_async_context(webhook_lifespan())
        yield


app = FastAPI(
    title="Telegram Post Publisher",
    version="0.1.0",
    docs_url="/docs" if DEV_MODE else None,
    redoc_url="/redoc" if DEV_MODE else None,
    openapi_url="/openapi.json" if DEV_MODE else None,
    lifespan=lifespan,
)

# Маршруты по SPEC: /tg/webhook, OAuth и /mcp (смонтирован в конце)
app.include_router(webhook_router)
if MCP_ENABLED:
    app.include_router(oauth_router)


# ─── Доменные ошибки → HTTP ───────────────────────────────────────────────────

_STATUS_BY_ERROR: dict[type[DomainError], int] = {
    NotFoundError: 404,
    PermissionDeniedError: 403,
    ConflictError: 409,
    InvalidInputError: 422,
    QuotaExceededError: 429,
}


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    status_code = next(
        (code for error_cls, code in _STATUS_BY_ERROR.items() if isinstance(exc, error_cls)),
        400,
    )
    return JSONResponse(status_code=status_code, content=exc.to_dict())


# ─── Служебное ────────────────────────────────────────────────────────────────


@app.get("/healthz")
async def health_check(db: AsyncSession = Depends(get_db)):
    res = await db.execute(text("SELECT 1"))
    return {"status": "ok", "db": res.scalar()}


# ─── MCP ──────────────────────────────────────────────────────────────────────

if MCP_ENABLED:
    # Последним: маршруты FastAPI выше проверяются раньше, всё прочее уходит в MCP
    app.mount("/", mcp_app)

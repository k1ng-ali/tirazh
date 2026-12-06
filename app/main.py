from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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

DEV_MODE = settings.DEV_MODE

# /mcp без авторизации допустим только локально: до OAuth (шаг 7) он работает
# от имени одного dev-пользователя и подключается лишь в DEV_MODE
MCP_ENABLED = DEV_MODE and settings.MCP_DEV_TELEGRAM_ID is not None and bool(settings.BOT_TOKEN)

if MCP_ENABLED:
    from app.mcp_server.server import mcp

    # Создаёт session_manager; приложение монтируется в конце файла
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if MCP_ENABLED:
        async with mcp.session_manager.run():
            yield
    else:
        yield


app = FastAPI(
    title="Telegram Post Publisher",
    version="0.1.0",
    docs_url="/docs" if DEV_MODE else None,
    redoc_url="/redoc" if DEV_MODE else None,
    openapi_url="/openapi.json" if DEV_MODE else None,
    lifespan=lifespan,
)

# Маршруты по SPEC: /mcp (шаг 6, ниже), /oauth/* и /.well-known/* (шаг 7),
# /tg/webhook (шаг 8).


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

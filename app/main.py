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

app = FastAPI(
    title="Telegram Post Publisher",
    version="0.1.0",
    docs_url="/docs" if DEV_MODE else None,
    redoc_url="/redoc" if DEV_MODE else None,
    openapi_url="/openapi.json" if DEV_MODE else None,
)

# Маршруты по SPEC: /mcp (шаг 6), /oauth/* и /.well-known/* (шаг 7),
# /tg/webhook (шаг 8). Подключаются здесь по мере готовности.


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

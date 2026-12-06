"""
Окружение MCP-инструмента: сессия БД, адаптер Telegram и текущий пользователь.

Инструменты тонкие: открыли scope → вызвали один метод сервиса → вернули схему.
Доменная ошибка превращается в ToolError: ИИ видит, что не так и что сделать.

Пользователь — владелец OAuth access-токена (subject = users.id). Токен уже
проверен SDK (RequireAuthMiddleware + OAuthProvider.load_access_token).
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import DomainError
from app.telegram.gateway import TelegramGateway


@dataclass
class McpState:
    """Живёт всё время работы сервера (lifespan MCP)."""

    tg: TelegramGateway


@asynccontextmanager
async def telegram_gateway() -> AsyncIterator[TelegramGateway]:
    bot = Bot(settings.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        yield TelegramGateway(bot)
    finally:
        await bot.session.close()


# Тесты подменяют обе фабрики: тестовая БД и FakeTelegram
gateway_factory = telegram_gateway
session_factory = AsyncSessionLocal


@asynccontextmanager
async def mcp_lifespan(_server) -> AsyncIterator[McpState]:
    async with gateway_factory() as tg:
        yield McpState(tg=tg)


@dataclass
class ToolScope:
    db: AsyncSession
    tg: TelegramGateway
    # users.id (не Telegram ID)
    user_id: int


def tool_error(exc: DomainError) -> ToolError:
    """{"error", "message", "hint"} одной строкой JSON — ИИ легко разобрать."""
    return ToolError(json.dumps(exc.to_dict(), ensure_ascii=False))


def current_user_id() -> int | None:
    """users.id владельца токена текущего запроса."""
    token = get_access_token()
    if token is None or not token.subject:
        return None
    return int(token.subject)


def resolve_user_id() -> int:
    user_id = current_user_id()
    if user_id is None:
        raise ToolError("Not authenticated")
    return user_id


@asynccontextmanager
async def tool_scope(ctx: Context) -> AsyncIterator[ToolScope]:
    state: McpState = ctx.request_context.lifespan_context
    async with session_factory() as db:
        try:
            user_id = resolve_user_id()
            yield ToolScope(db=db, tg=state.tg, user_id=user_id)
        except DomainError as exc:
            await db.rollback()
            raise tool_error(exc) from None

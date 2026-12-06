"""
Миграции совпадают с моделями и откатываются: upgrade → сравнение → downgrade → upgrade.
"""

import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app.core.database import Base
from tests.db.conftest import alembic_config

pytestmark = pytest.mark.db


def _schema_diff(url: str) -> list:
    async def run() -> list:
        engine = create_async_engine(url)
        async with engine.connect() as conn:
            diff = await conn.run_sync(
                lambda sync_conn: compare_metadata(
                    MigrationContext.configure(sync_conn, opts={"compare_type": True}),
                    Base.metadata,
                )
            )
        await engine.dispose()
        return diff

    return asyncio.run(run())


def test_migrations_match_models_and_roundtrip(empty_db_url):
    config = alembic_config(empty_db_url)

    command.upgrade(config, "head")
    assert _schema_diff(empty_db_url) == []

    command.downgrade(config, "base")
    command.upgrade(config, "head")
    assert _schema_diff(empty_db_url) == []


def _execute(url: str, *statements: str) -> list:
    """Выполнить SQL и вернуть строки последнего запроса."""

    async def run() -> list:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            for statement in statements:
                result = await conn.execute(text(statement))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    return asyncio.run(run())


def test_post_media_migration_moves_images_both_ways(empty_db_url):
    """SPEC 1.2: posts.image_url / image_file_id переезжают в post_media и обратно."""
    config = alembic_config(empty_db_url)
    command.upgrade(config, "c7e2a4b9d1f3")
    _execute(
        empty_db_url,
        "INSERT INTO channels (id, telegram_chat_id, title, bot_status) "
        "VALUES (1, -100, 'C', 'administrator')",
        "INSERT INTO posts (id, channel_id, text, image_url, image_file_id) "
        "VALUES (1, 1, 'with image', 'https://example.com/a.png', 'file-1'), (2, 1, 'text only', NULL, NULL)",
    )

    command.upgrade(config, "e5d2b7a1c9f4")
    rows = _execute(empty_db_url, "SELECT post_id, position, kind, url, file_id FROM post_media")
    assert [tuple(row) for row in rows] == [(1, 0, "photo", "https://example.com/a.png", "file-1")]

    command.downgrade(config, "c7e2a4b9d1f3")
    rows = _execute(empty_db_url, "SELECT id, image_url, image_file_id FROM posts ORDER BY id")
    assert [tuple(row) for row in rows] == [(1, "https://example.com/a.png", "file-1"), (2, None, None)]

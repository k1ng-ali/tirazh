"""
Миграции совпадают с моделями и откатываются: upgrade → сравнение → downgrade → upgrade.
"""

import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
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

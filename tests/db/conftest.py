"""
Фикстуры для тестов на живом PostgreSQL.

- migrated_db_url: временная БД со схемой head — одна на весь прогон;
- db: сессия к ней, перед каждым тестом таблицы очищаются (TRUNCATE);
- empty_db_url: отдельная пустая БД для теста самих миграций.

Основную БД не трогаем. Если Postgres недоступен — тесты пропускаются.

Почему БД одна на прогон: на Windows с Docker/Hyper-V часть динамических портов
зарезервирована, и создание event loop (asyncio.run) изредка падает с
WinError 10013. Чем меньше event loop'ов, тем реже это случается — и быстрее тесты.
"""

import asyncio
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.core.config import settings
from app.core.database import Base

ROOT = Path(__file__).resolve().parents[2]


def _admin_dsn() -> str:
    return (
        f"postgresql://{settings.DB_USER}:{settings.DB_PASSWORD}"
        f"@{settings.DB_HOST}:{settings.DB_PORT}/postgres"
    )


def _db_url(name: str) -> str:
    return settings.get_db_url.rsplit("/", 1)[0] + f"/{name}"


async def _recreate_db(name: str, drop_only: bool = False) -> None:
    conn = await asyncpg.connect(_admin_dsn(), timeout=3)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        if not drop_only:
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def _create_or_skip(name: str) -> str:
    try:
        asyncio.run(_recreate_db(name))
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        pytest.skip(f"PostgreSQL недоступен: {exc}")
    return _db_url(name)


def alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "app" / "migrations"))
    config.attributes["db_url"] = url
    return config


@pytest.fixture
def empty_db_url():
    name = f"{settings.DB_NAME}_test_migrations"
    yield _create_or_skip(name)
    asyncio.run(_recreate_db(name, drop_only=True))


@pytest.fixture(scope="session")
def migrated_db_url():
    """Синхронная: env.py миграций сам вызывает asyncio.run."""
    name = f"{settings.DB_NAME}_test"
    url = _create_or_skip(name)
    command.upgrade(alembic_config(url), "head")
    yield url
    asyncio.run(_recreate_db(name, drop_only=True))


@pytest_asyncio.fixture
async def db(migrated_db_url) -> AsyncSession:
    engine = create_async_engine(migrated_db_url)
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()

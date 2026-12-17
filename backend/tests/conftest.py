import asyncio
import os
from collections.abc import AsyncIterator

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

# Settings are read at import time of app.main: provide test values first.
os.environ.setdefault("ENV", "test")
os.environ.setdefault("POSTGRES_DB", "pvp")
os.environ.setdefault("POSTGRES_USER", "pvp")
os.environ.setdefault("POSTGRES_PASSWORD", "test-password")
os.environ.setdefault("REDIS_PASSWORD", "test-password")
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-at-least-32-characters")

import uvicorn
from redis.asyncio import Redis

from app.auth import otp
from app.core.config import get_settings
from app.core.redis import create_redis
from app.main import app
from app.realtime.manager import ConnectionManager
from tests.fakes import FakeSms

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    # ASGITransport does not run the lifespan: no real DB/Redis is touched.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


# --- PostgreSQL ---------------------------------------------------------------
# Tests that use the `engine` / `session` fixtures run against a dedicated
# database, <POSTGRES_DB>_test, rebuilt from the Alembic migrations at the
# start of each test session. Without a reachable PostgreSQL they are
# skipped, unless REQUIRE_DB=1 (set in CI) turns that into a failure.


def _alembic_config(url: URL) -> Config:
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


async def _recreate_database(admin_url: URL, name: str) -> None:
    engine = create_async_engine(admin_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def database_url() -> URL:
    settings = get_settings()
    admin_url = settings.database_url.set(database="postgres")
    test_url = settings.database_url.set(database=f"{settings.postgres_db}_test")
    try:
        asyncio.run(_recreate_database(admin_url, str(test_url.database)))
    except OSError as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"PostgreSQL unreachable ({exc}); start it with `make up`")

    cfg = _alembic_config(test_url)
    # Round trip: every run also proves the migrations can be rolled back.
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    return test_url


@pytest.fixture
async def engine(database_url: URL) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, pool_size=20, max_overflow=30)
    await _reset_data(engine)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


async def _reset_data(engine: AsyncEngine) -> None:
    """Empty every table but keep the PLATFORM account created by the migration.

    The append-only triggers are disabled for the duration of this one
    transaction: only the test database owner can do that.
    """
    async with engine.begin() as conn:
        await conn.execute(text("ALTER TABLE ledger_entries DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM ledger_entries"))
        await conn.execute(text("ALTER TABLE ledger_entries ENABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM match_players"))
        await conn.execute(text("DELETE FROM matches"))
        await conn.execute(text("DELETE FROM game_configs"))
        await conn.execute(text("DELETE FROM payment_requests"))
        await conn.execute(text("DELETE FROM reconciliation_runs"))
        await conn.execute(text("DELETE FROM refresh_tokens"))
        await conn.execute(text("DELETE FROM chat_reports"))
        await conn.execute(text("DELETE FROM sanctions"))
        await conn.execute(text("DELETE FROM chat_messages"))
        await conn.execute(
            text(
                "DELETE FROM wallets WHERE user_id IN (SELECT id FROM users WHERE role <> 'system')"
            )
        )
        await conn.execute(text("DELETE FROM users WHERE role <> 'system'"))
        await conn.execute(
            text(
                "UPDATE wallets SET available_balance = 0, locked_balance = 0, "
                "bonus_balance = 0, withdrawal_hold = 0, version = 0"
            )
        )


# --- Redis --------------------------------------------------------------------
# Tests use Redis DB 15, emptied before each test; never the application's DB.

TEST_REDIS_DB = 15


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    settings = get_settings().model_copy(update={"redis_db": TEST_REDIS_DB})
    client = create_redis(settings)
    try:
        await client.ping()
    except OSError as exc:
        await client.aclose()
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"Redis unreachable ({exc}); start it with `make up`")
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def api(engine: AsyncEngine, redis: Redis) -> AsyncIterator[AsyncClient]:
    """HTTP client on the real app, wired to the test database and test Redis."""
    app.state.engine = engine
    app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    app.state.redis = redis
    app.state.ws_manager = manager = ConnectionManager(redis)
    await manager.start()
    transport = ASGITransport(app=app, client=("203.0.113.7", 4242))
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac
    finally:
        await manager.stop()
        app.dependency_overrides.clear()


@pytest.fixture
def sms(monkeypatch: pytest.MonkeyPatch) -> FakeSms:
    """Every SMS sent by the app lands here instead of the console sender."""
    fake = FakeSms()
    monkeypatch.setattr(otp, "sms_sender", lambda settings: fake)
    return fake


@pytest.fixture
async def live(api: AsyncClient) -> AsyncIterator[str]:
    """A real Uvicorn server on a free port, sharing the DB, Redis and manager of ``api``."""
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task

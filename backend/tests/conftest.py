import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

# Settings are read at import time of app.main: provide test values first.
os.environ.setdefault("ENV", "test")
os.environ.setdefault("POSTGRES_DB", "pvp_test")
os.environ.setdefault("POSTGRES_USER", "pvp")
os.environ.setdefault("POSTGRES_PASSWORD", "test-password")
os.environ.setdefault("REDIS_PASSWORD", "test-password")
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-at-least-32-characters")

from app.main import app


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    # ASGITransport does not run the lifespan: no real DB/Redis is touched.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()

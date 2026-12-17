"""Liveness / readiness probes used by Docker healthchecks and monitoring."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])

Probe = Callable[[], Awaitable[None]]
PROBE_TIMEOUT_S = 2.0


def get_probes(request: Request) -> dict[str, Probe]:
    """Readiness probes; overridden in tests."""
    engine = request.app.state.engine
    redis = request.app.state.redis

    async def postgres() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def redis_ping() -> None:
        await redis.ping()

    return {"postgres": postgres, "redis": redis_ping}


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(
    response: Response, probes: Annotated[dict[str, Probe], Depends(get_probes)]
) -> dict[str, object]:
    async def run(name: str, probe: Probe) -> tuple[str, bool]:
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_S):
                await probe()
            return name, True
        except Exception:
            logger.warning("readiness probe failed", extra={"probe": name}, exc_info=True)
            return name, False

    results = dict(await asyncio.gather(*(run(n, p) for n, p in probes.items())))
    healthy = all(results.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ok" if healthy else "degraded",
        "checks": {name: "ok" if ok else "fail" for name, ok in results.items()},
    }

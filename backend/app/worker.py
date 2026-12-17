"""Background worker process.

Will host the jobs that must not live inside an HTTP worker (cahier des
charges §8): Redis game timers, crash recovery of orphan matches, payment
reconciliation, daily ledger reconciliation.

Running now: the heartbeat (PostgreSQL + Redis reachable) and the daily
ledger / wallets reconciliation, in its own task so a long check never
delays the heartbeat.
"""

import asyncio
import logging
import signal
import socket
import time
from pathlib import Path

from sqlalchemy import text

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.redis import create_redis
from app.db.session import create_engine
from app.finance import reconciliation

HEARTBEAT_FILE = Path("/tmp/worker.heartbeat")  # noqa: S108  # tmpfs inside the container
HEARTBEAT_INTERVAL_S = 5
HEARTBEAT_TTL_S = 30

logger = logging.getLogger("app.worker")


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    redis = create_redis(settings)
    worker_id = socket.gethostname()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    logger.info("worker started", extra={"worker_id": worker_id})
    reconciliation_task = asyncio.create_task(
        reconciliation.scheduler_loop(engine, settings.reconciliation_hour_utc, stop),
        name="reconciliation",
    )
    try:
        while not stop.is_set():
            try:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                await redis.set(
                    f"worker:heartbeat:{worker_id}", int(time.time()), ex=HEARTBEAT_TTL_S
                )
                await asyncio.to_thread(HEARTBEAT_FILE.touch)
            except Exception:
                logger.exception("worker heartbeat failed")
            try:
                async with asyncio.timeout(HEARTBEAT_INTERVAL_S):
                    await stop.wait()
            except TimeoutError:
                pass
    finally:
        stop.set()
        await reconciliation_task
        await redis.aclose()
        await engine.dispose()
        logger.info("worker stopped", extra={"worker_id": worker_id})


if __name__ == "__main__":
    asyncio.run(run())

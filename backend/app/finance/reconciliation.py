"""Daily reconciliation of wallets against the ledger (cahier des charges §7).

For every user and every balance (available, locked, bonus, withdrawal
hold), the wallet must equal the sum of its ledger rows. Any discrepancy is
logged as CRITICAL (admin alert) and recorded in reconciliation_runs; while
the latest run is not OK, automatic withdrawals are blocked
(``auto_withdrawals_allowed``).

Wallets and ledger are compared inside one SQL statement, which PostgreSQL
runs on a single snapshot: a settlement committed during the check cannot
show up as a false discrepancy. The REPEATABLE READ transaction keeps the
second query (totals) on that same snapshot.

Manual run:  python -m app.finance.reconciliation   (make reconcile)
"""

import asyncio
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models import ReconciliationRun

logger = logging.getLogger(__name__)

MAX_REPORTED = 100  # discrepancies kept in the run record; the count is always exact
CHECK_INTERVAL_S = 60
# pg_advisory_lock key, so that only one worker runs the scheduled check.
ADVISORY_LOCK_KEY = 0x5245434F4E  # "RECON"

_DISCREPANCIES_SQL = text(
    """
    WITH balances AS (
        SELECT user_id, 'AVAILABLE' AS account, available_balance AS balance FROM wallets
        UNION ALL SELECT user_id, 'LOCKED', locked_balance FROM wallets
        UNION ALL SELECT user_id, 'BONUS', bonus_balance FROM wallets
        UNION ALL SELECT user_id, 'WITHDRAWAL_HOLD', withdrawal_hold FROM wallets
    ),
    ledger AS (
        SELECT user_id, account, SUM(amount) AS total
        FROM ledger_entries GROUP BY user_id, account
    )
    SELECT COALESCE(b.user_id, l.user_id) AS user_id,
           COALESCE(b.account, l.account) AS account,
           COALESCE(b.balance, 0) AS wallet,
           COALESCE(l.total, 0) AS ledger
    FROM balances b
    FULL OUTER JOIN ledger l ON l.user_id = b.user_id AND l.account = b.account
    WHERE COALESCE(b.balance, 0) <> COALESCE(l.total, 0)
    ORDER BY 1, 2
    """
)

_TOTALS_SQL = text(
    """
    SELECT
        (SELECT COUNT(*) FROM wallets),
        (SELECT COALESCE(SUM(available_balance + locked_balance + bonus_balance
                             + withdrawal_hold), 0) FROM wallets),
        (SELECT COALESCE(SUM(amount), 0) FROM ledger_entries)
    """
)


@dataclass(frozen=True, slots=True)
class Discrepancy:
    user_id: int
    account: str
    wallet: int
    ledger: int

    @property
    def gap(self) -> int:
        return self.wallet - self.ledger


@dataclass(frozen=True, slots=True)
class Report:
    wallets_checked: int
    balances_total: int
    ledger_total: int
    discrepancies: list[Discrepancy]

    @property
    def ok(self) -> bool:
        return not self.discrepancies and self.balances_total == self.ledger_total


async def check(engine: AsyncEngine) -> Report:
    """Compare every balance with the ledger, on one consistent snapshot."""
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="REPEATABLE READ")
        async with conn.begin():
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = (await conn.execute(_DISCREPANCIES_SQL)).all()
            wallets, balances_total, ledger_total = (await conn.execute(_TOTALS_SQL)).one()
    return Report(
        wallets_checked=int(wallets),
        balances_total=int(balances_total),
        ledger_total=int(ledger_total),
        discrepancies=[Discrepancy(int(r[0]), str(r[1]), int(r[2]), int(r[3])) for r in rows],
    )


async def run(engine: AsyncEngine, trigger: str = "manual") -> ReconciliationRun:
    """Check, record the result, and raise the alert if anything is off."""
    started_at = datetime.now(UTC)
    report = await check(engine)
    record = ReconciliationRun(
        run_date=started_at.date(),
        trigger=trigger,
        started_at=started_at,
        wallets_checked=report.wallets_checked,
        balances_total=report.balances_total,
        ledger_total=report.ledger_total,
        discrepancy_count=len(report.discrepancies),
        discrepancies_json=[
            {**asdict(d), "gap": d.gap} for d in report.discrepancies[:MAX_REPORTED]
        ],
        ok=report.ok,
    )
    async with async_sessionmaker(engine, expire_on_commit=False)() as session, session.begin():
        session.add(record)

    details = {
        "trigger": trigger,
        "wallets_checked": report.wallets_checked,
        "balances_total": report.balances_total,
        "ledger_total": report.ledger_total,
        "discrepancy_count": len(report.discrepancies),
    }
    if report.ok:
        logger.info("reconciliation ok", extra=details)
    else:
        logger.critical(
            "RECONCILIATION MISMATCH: automatic withdrawals blocked",
            extra={**details, "discrepancies": record.discrepancies_json[:10]},
        )
    return record


async def run_scheduled_if_due(
    engine: AsyncEngine, hour_utc: int, now: datetime | None = None
) -> ReconciliationRun | None:
    """Run today's scheduled check once, from whichever worker gets there first."""
    now = now or datetime.now(UTC)
    if now.hour < hour_utc:
        return None
    async with engine.connect() as lock_conn:
        got_lock = await lock_conn.scalar(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": ADVISORY_LOCK_KEY}
        )
        if not got_lock:
            return None
        try:
            if await _scheduled_run_exists(engine, now.date()):
                return None
            try:
                return await run(engine, trigger="scheduled")
            except IntegrityError:  # another process recorded today's run meanwhile
                return None
        finally:
            await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": ADVISORY_LOCK_KEY})
            await lock_conn.commit()


async def auto_withdrawals_allowed(session: AsyncSession) -> bool:
    """Automatic withdrawals need a latest reconciliation that found no discrepancy."""
    latest = await session.scalar(
        select(ReconciliationRun.ok).order_by(ReconciliationRun.id.desc()).limit(1)
    )
    return bool(latest)


async def scheduler_loop(engine: AsyncEngine, hour_utc: int, stop: asyncio.Event) -> None:
    """Worker task: check every minute whether today's run is due."""
    while not stop.is_set():
        try:
            await run_scheduled_if_due(engine, hour_utc)
        except Exception:
            logger.exception("scheduled reconciliation failed")
        try:
            async with asyncio.timeout(CHECK_INTERVAL_S):
                await stop.wait()
        except TimeoutError:
            pass


async def _scheduled_run_exists(engine: AsyncEngine, day: date) -> bool:
    async with engine.connect() as conn:
        found = await conn.scalar(
            select(ReconciliationRun.id)
            .where(ReconciliationRun.run_date == day, ReconciliationRun.trigger == "scheduled")
            .limit(1)
        )
    return found is not None


async def _main() -> int:
    from app.core.config import get_settings
    from app.core.logging import configure_logging
    from app.db.session import create_engine

    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    try:
        record = await run(engine, trigger="manual")
    finally:
        await engine.dispose()
    return 0 if record.ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))

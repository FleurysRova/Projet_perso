"""Daily reconciliation (cahier des charges §7): wallets must equal the ledger."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.finance import reconciliation, wallet
from app.finance.pot import Prize
from app.models import MatchStatus, ReconciliationRun
from tests.test_wallet import make_match, make_player, run, seat, set_status


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _play_a_few_matches(sm: async_sessionmaker[AsyncSession]) -> None:
    alice = await make_player(sm, "alice", 10_000)
    bob = await make_player(sm, "bob", 10_000)
    settled = await make_match(sm)
    await seat(sm, settled, alice, 1)
    await seat(sm, settled, bob, 2)
    await set_status(sm, settled, MatchStatus.ACTIVE)
    await run(sm, lambda s: wallet.settle_match(s, settled, [Prize(100, (1,))]))
    cancelled = await make_match(sm)
    await seat(sm, cancelled, alice, 1)
    await run(sm, lambda s: wallet.cancel_match(s, cancelled, "timeout"))
    waiting = await make_match(sm)
    await seat(sm, waiting, bob, 1)  # stake still locked


async def test_consistent_books_pass(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await _play_a_few_matches(sessions)
    record = await reconciliation.run(engine)
    assert record.ok
    assert record.discrepancy_count == 0
    assert record.balances_total == record.ledger_total == 20_000
    assert record.wallets_checked == 3  # alice, bob, PLATFORM
    async with sessions() as s:
        assert await reconciliation.auto_withdrawals_allowed(s)


async def test_balance_changed_outside_the_ledger_is_caught(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _play_a_few_matches(sessions)
    async with sessions() as s, s.begin():
        bob = await s.scalar(text("SELECT id FROM users WHERE username = 'bob'"))
        # A bug (or an attacker) credits a wallet without writing the ledger.
        await s.execute(
            text("UPDATE wallets SET locked_balance = locked_balance + 500 WHERE user_id = :u"),
            {"u": bob},
        )

    with caplog.at_level(logging.CRITICAL):
        record = await reconciliation.run(engine)

    assert not record.ok
    assert record.discrepancy_count == 1
    assert record.discrepancies_json == [
        {"user_id": bob, "account": "LOCKED", "wallet": 1_500, "ledger": 1_000, "gap": 500}
    ]
    assert "RECONCILIATION MISMATCH" in caplog.text
    async with sessions() as s:
        assert not await reconciliation.auto_withdrawals_allowed(s)


async def test_ledger_rows_without_wallet_are_caught(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    alice = await make_player(sessions, "alice", 1_000)
    async with sessions() as s, s.begin():
        await s.execute(text("DELETE FROM wallets WHERE user_id = :u"), {"u": alice})
    record = await reconciliation.run(engine)
    assert not record.ok
    assert record.discrepancies_json[0]["user_id"] == alice
    assert record.discrepancies_json[0]["ledger"] == 1_000


async def test_withdrawals_blocked_until_a_run_is_ok(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        assert not await reconciliation.auto_withdrawals_allowed(s)  # never checked yet
    await reconciliation.run(engine)
    async with sessions() as s:
        assert await reconciliation.auto_withdrawals_allowed(s)


async def test_scheduled_run_happens_once_a_day_across_workers(engine: AsyncEngine) -> None:
    before = datetime(2026, 12, 17, 1, 59, tzinfo=UTC)
    due = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)
    assert await reconciliation.run_scheduled_if_due(engine, 2, before) is None

    # Five workers wake up at the same time: only one runs the check.
    results = await asyncio.gather(
        *(reconciliation.run_scheduled_if_due(engine, 2, due) for _ in range(5))
    )
    assert sum(r is not None for r in results) == 1
    assert await reconciliation.run_scheduled_if_due(engine, 2, due) is None

    async with engine.connect() as conn:
        count = await conn.scalar(select(func.count()).select_from(ReconciliationRun))
    assert count == 1


async def test_check_does_not_report_concurrent_settlements(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    """Settlements committed while the check runs never show up as discrepancies.

    Guards against splitting the comparison into several statements, which
    would read wallets and ledger at different moments.
    """
    players = [await make_player(sessions, f"p{i}", 50_000) for i in range(6)]
    matches = []
    for i in range(20):
        match_id = await make_match(sessions)
        await seat(sessions, match_id, players[i % 6], 1)
        await seat(sessions, match_id, players[(i + 1) % 6], 2)
        await set_status(sessions, match_id, MatchStatus.ACTIVE)
        matches.append(match_id)

    async def settle(m: uuid.UUID) -> None:
        await run(sessions, lambda s: wallet.settle_match(s, m, [Prize(100, (2,))]))

    async def check_repeatedly() -> list[bool]:
        return [(await reconciliation.check(engine)).ok for _ in range(10)]

    checks, *_ = await asyncio.gather(check_repeatedly(), *(settle(m) for m in matches))
    assert all(checks)

"""Wallet service against a real PostgreSQL (cahier des charges §7, §10)."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.finance import wallet
from app.finance.pot import Prize
from app.models import (
    PLATFORM_USERNAME,
    GameConfig,
    LedgerAccount,
    LedgerEntry,
    LedgerEntryType,
    Match,
    MatchMode,
    MatchPlayer,
    MatchStatus,
    PlayerResult,
    User,
    Wallet,
)

STAKE = 1_000
BPS = 800

# --- Helpers ----------------------------------------------------------------------


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def make_player(sm: async_sessionmaker[AsyncSession], name: str, funds: int = 0) -> int:
    async with sm() as s, s.begin():
        user = User(username=name, phone=f"+2613{uuid.uuid4().int % 10**8:08d}")
        s.add(user)
        await s.flush()
        s.add(Wallet(user_id=user.id))
        await s.flush()
        if funds:
            await wallet.adjust(s, user.id, funds, idempotency_key=f"seed:{name}", reason="test")
        return user.id


async def make_match(
    sm: async_sessionmaker[AsyncSession],
    mode: MatchMode = MatchMode.PAID,
    stake: int = STAKE,
) -> uuid.UUID:
    async with sm() as s, s.begin():
        if await s.get(GameConfig, ("tsabo_sivy", 1)) is None:
            s.add(
                GameConfig(
                    game_code="tsabo_sivy",
                    version=1,
                    display_name="Tsabo Sivy",
                    stake_tiers=[500, 1_000],
                    min_players=2,
                    max_players=6,
                    commission_bps=BPS,
                    turn_timeout_sec=10,
                    payout_shares_json={"1": 100},
                    rules_json={},
                )
            )
            await s.flush()
        match = Match(
            game_code="tsabo_sivy",
            config_version=1,
            mode=mode,
            stake_amount=stake if mode is MatchMode.PAID else 0,
            commission_bps=BPS,
        )
        s.add(match)
        await s.flush()
        return match.id


async def seat(
    sm: async_sessionmaker[AsyncSession], match_id: uuid.UUID, user_id: int, seat_number: int
) -> None:
    """Join a match: lock the stake and take a seat, as matchmaking will (step 4)."""
    async with sm() as s, s.begin():
        match = await s.get(Match, match_id)
        assert match is not None
        if match.mode is MatchMode.PAID:
            await wallet.lock_stake(s, user_id, match_id, match.stake_amount)
        s.add(
            MatchPlayer(
                match_id=match_id,
                seat_number=seat_number,
                user_id=user_id,
                stake_amount=match.stake_amount,
            )
        )


async def set_status(
    sm: async_sessionmaker[AsyncSession], match_id: uuid.UUID, status: MatchStatus
) -> None:
    async with sm() as s, s.begin():
        match = await s.get(Match, match_id)
        assert match is not None
        match.status = status


async def balances(sm: async_sessionmaker[AsyncSession], user_id: int) -> tuple[int, int]:
    async with sm() as s:
        w = await s.get(Wallet, user_id)
        assert w is not None
        return w.available_balance, w.locked_balance


async def platform_id(sm: async_sessionmaker[AsyncSession]) -> int:
    async with sm() as s:
        uid = await s.scalar(select(User.id).where(User.username == PLATFORM_USERNAME))
        assert uid is not None
        return uid


async def assert_ledger_matches_wallets(sm: async_sessionmaker[AsyncSession]) -> None:
    """Every balance of every wallet equals the sum of its ledger rows."""
    async with sm() as s:
        sums = {
            (uid, acc): total
            for uid, acc, total in await s.execute(
                select(
                    LedgerEntry.user_id, LedgerEntry.account, func.sum(LedgerEntry.amount)
                ).group_by(LedgerEntry.user_id, LedgerEntry.account)
            )
        }
        for w in await s.scalars(select(Wallet)):
            assert w.available_balance == sums.get((w.user_id, LedgerAccount.AVAILABLE), 0)
            assert w.locked_balance == sums.get((w.user_id, LedgerAccount.LOCKED), 0)
            assert w.bonus_balance == sums.get((w.user_id, LedgerAccount.BONUS), 0)
            assert w.withdrawal_hold == sums.get((w.user_id, LedgerAccount.WITHDRAWAL_HOLD), 0)


async def run(
    sm: async_sessionmaker[AsyncSession], op: Callable[[AsyncSession], Awaitable[Any]]
) -> Any:
    async with sm() as s, s.begin():
        return await op(s)


# --- Single operations ----------------------------------------------------------------


async def test_lock_moves_stake_and_writes_two_rows(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)

    assert await balances(sessions, alice) == (4_000, 1_000)
    async with sessions() as s:
        rows = list(
            await s.scalars(
                select(LedgerEntry).where(LedgerEntry.type == LedgerEntryType.STAKE_LOCK)
            )
        )
    assert sorted((r.account, r.amount, r.balance_after) for r in rows) == [
        (LedgerAccount.AVAILABLE, -1_000, 4_000),
        (LedgerAccount.LOCKED, 1_000, 1_000),
    ]
    await assert_ledger_matches_wallets(sessions)


async def test_lock_without_funds_is_refused_and_writes_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    bob = await make_player(sessions, "bob", 999)
    match_id = await make_match(sessions)
    with pytest.raises(wallet.InsufficientFundsError):
        await run(sessions, lambda s: wallet.lock_stake(s, bob, match_id, STAKE))
    assert await balances(sessions, bob) == (999, 0)
    await assert_ledger_matches_wallets(sessions)


async def test_lock_is_idempotent(sessions: async_sessionmaker[AsyncSession]) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    match_id = await make_match(sessions)
    assert await run(sessions, lambda s: wallet.lock_stake(s, alice, match_id, STAKE)) is True
    assert await run(sessions, lambda s: wallet.lock_stake(s, alice, match_id, STAKE)) is False
    assert await balances(sessions, alice) == (4_000, 1_000)


async def test_refund_reads_the_locked_amount_and_is_idempotent(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    assert await run(sessions, lambda s: wallet.refund_stake(s, alice, match_id)) is True
    assert await run(sessions, lambda s: wallet.refund_stake(s, alice, match_id)) is False
    assert await balances(sessions, alice) == (5_000, 0)
    await assert_ledger_matches_wallets(sessions)


async def test_refund_without_stake_is_refused(sessions: async_sessionmaker[AsyncSession]) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    match_id = await make_match(sessions)
    with pytest.raises(wallet.InvalidOperationError, match="no stake"):
        await run(sessions, lambda s: wallet.refund_stake(s, alice, match_id))


async def test_cancel_match_refunds_everyone_without_commission(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    players = [await make_player(sessions, f"p{i}", 3_000) for i in range(3)]
    match_id = await make_match(sessions)
    for i, uid in enumerate(players, start=1):
        await seat(sessions, match_id, uid, i)

    assert await run(sessions, lambda s: wallet.cancel_match(s, match_id, "crash")) == 3
    assert await run(sessions, lambda s: wallet.cancel_match(s, match_id, "crash")) == 0
    for uid in players:
        assert await balances(sessions, uid) == (3_000, 0)
    assert await balances(sessions, await platform_id(sessions)) == (0, 0)
    async with sessions() as s:
        match = await s.get(Match, match_id)
        assert match is not None
        assert (match.status, match.cancel_reason) == (MatchStatus.CANCELLED, "crash")
    await assert_ledger_matches_wallets(sessions)


async def test_settle_duel_pays_winner_and_platform(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    bob = await make_player(sessions, "bob", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)

    result = await run(sessions, lambda s: wallet.settle_match(s, match_id, [Prize(100, (2,))]))
    assert result is not None
    assert result.commission == 160

    assert await balances(sessions, alice) == (4_000, 0)
    assert await balances(sessions, bob) == (4_000 + 1_840, 0)
    assert await balances(sessions, await platform_id(sessions)) == (160, 0)
    async with sessions() as s:
        match = await s.get(Match, match_id)
        assert match is not None
        assert (match.status, match.total_pot, match.commission_amount) == (
            MatchStatus.FINISHED,
            2_000,
            160,
        )
        seats = {
            p.seat_number: (p.result, p.payout_amount)
            for p in await s.scalars(select(MatchPlayer).where(MatchPlayer.match_id == match_id))
        }
    assert seats == {1: (PlayerResult.LOSS, 0), 2: (PlayerResult.WIN, 1_840)}
    await assert_ledger_matches_wallets(sessions)


async def test_settle_twice_pays_once(sessions: async_sessionmaker[AsyncSession]) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    bob = await make_player(sessions, "bob", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)
    prizes = [Prize(100, (1,))]
    assert await run(sessions, lambda s: wallet.settle_match(s, match_id, prizes)) is not None
    assert await run(sessions, lambda s: wallet.settle_match(s, match_id, prizes)) is None
    assert await balances(sessions, alice) == (5_840, 0)


async def test_refunded_then_settled_is_refused(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    bob = await make_player(sessions, "bob", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)
    await run(sessions, lambda s: wallet.refund_stake(s, alice, match_id))
    with pytest.raises(wallet.InvalidOperationError, match="refunded"):
        await run(sessions, lambda s: wallet.settle_match(s, match_id, [Prize(100, (1,))]))
    assert await balances(sessions, alice) == (5_000, 0)
    assert await balances(sessions, bob) == (4_000, 1_000)


async def test_settled_match_cannot_be_refunded(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    bob = await make_player(sessions, "bob", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)
    await run(sessions, lambda s: wallet.settle_match(s, match_id, [Prize(100, (1,))]))
    with pytest.raises(wallet.InvalidOperationError, match="already settled"):
        await run(sessions, lambda s: wallet.refund_stake(s, bob, match_id))


async def test_practice_match_writes_no_ledger_entry(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice")
    bob = await make_player(sessions, "bob")
    match_id = await make_match(sessions, MatchMode.PRACTICE)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)
    with pytest.raises(wallet.InvalidOperationError, match="practice"):
        await run(sessions, lambda s: wallet.lock_stake(s, alice, match_id, STAKE))
    await run(sessions, lambda s: wallet.settle_match(s, match_id, [Prize(100, (1,))]))
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(LedgerEntry)) == 0


async def test_adjust_needs_reason_and_cannot_overdraw(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 1_000)
    with pytest.raises(wallet.InvalidOperationError, match="reason"):
        await run(sessions, lambda s: wallet.adjust(s, alice, 10, idempotency_key="a", reason=" "))
    with pytest.raises(wallet.InsufficientFundsError):
        await run(
            sessions,
            lambda s: wallet.adjust(s, alice, -1_001, idempotency_key="b", reason="fix"),
        )
    assert await balances(sessions, alice) == (1_000, 0)


# --- Concurrency (exit criterion of step 2) -------------------------------------------------


async def test_100_concurrent_stakes_never_overdraw(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """100 simultaneous STAKE_LOCK of 1 000 Ar on a 50 000 Ar wallet: exactly 50 succeed."""
    alice = await make_player(sessions, "alice", 50_000)
    match_ids = [await make_match(sessions) for _ in range(100)]

    async def attempt(match_id: uuid.UUID) -> bool:
        try:
            return bool(await run(sessions, lambda s: wallet.lock_stake(s, alice, match_id, STAKE)))
        except wallet.InsufficientFundsError:
            return False

    results = await asyncio.gather(*(attempt(m) for m in match_ids))
    assert sum(results) == 50
    assert await balances(sessions, alice) == (0, 50_000)
    await assert_ledger_matches_wallets(sessions)


async def test_100_concurrent_identical_credits_apply_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice")

    async def credit() -> bool:
        return bool(
            await run(
                sessions,
                lambda s: wallet.adjust(s, alice, 5_000, idempotency_key="dup", reason="test"),
            )
        )

    results = await asyncio.gather(*(credit() for _ in range(100)))
    assert sum(results) == 1
    assert await balances(sessions, alice) == (5_000, 0)
    await assert_ledger_matches_wallets(sessions)


async def test_concurrent_settlements_of_one_match_pay_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    alice = await make_player(sessions, "alice", 5_000)
    bob = await make_player(sessions, "bob", 5_000)
    match_id = await make_match(sessions)
    await seat(sessions, match_id, alice, 1)
    await seat(sessions, match_id, bob, 2)
    await set_status(sessions, match_id, MatchStatus.ACTIVE)

    results = await asyncio.gather(
        *(
            run(sessions, lambda s: wallet.settle_match(s, match_id, [Prize(100, (2,))]))
            for _ in range(20)
        )
    )
    assert sum(r is not None for r in results) == 1
    assert await balances(sessions, bob) == (5_840, 0)
    assert await balances(sessions, await platform_id(sessions)) == (160, 0)
    await assert_ledger_matches_wallets(sessions)


async def test_crossed_settlements_do_not_deadlock(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Matches sharing players, seated in opposite orders, settled at the same time."""
    players = [await make_player(sessions, f"p{i}", 100_000) for i in range(4)]
    matches = []
    for i in range(30):
        a, b = players[i % 4], players[(i + 1 + i // 4) % 4]
        if a == b:
            continue
        match_id = await make_match(sessions)
        # Opposite seat orders: wallets would be locked in opposite orders
        # if the service did not sort them by user_id.
        first, second = (a, b) if i % 2 else (b, a)
        await seat(sessions, match_id, first, 1)
        await seat(sessions, match_id, second, 2)
        await set_status(sessions, match_id, MatchStatus.ACTIVE)
        matches.append(match_id)

    async with asyncio.timeout(30):
        await asyncio.gather(
            *(
                run(sessions, lambda s, m=m: wallet.settle_match(s, m, [Prize(100, (1,))]))
                for m in matches
            )
        )

    total = 0
    for uid in players:
        total += sum(await balances(sessions, uid))
    platform = sum(await balances(sessions, await platform_id(sessions)))
    assert total + platform == 4 * 100_000
    assert platform == len(matches) * 160
    await assert_ledger_matches_wallets(sessions)

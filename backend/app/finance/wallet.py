"""Wallet service: every movement of money goes through here (cahier des charges §7, §10).

Rules enforced:
- each movement of a balance writes one ledger row (account, signed amount,
  balance_after) and updates the wallet in the same transaction;
- rows are locked with SELECT ... FOR UPDATE, the match row first, then the
  wallets in ascending user_id order, so concurrent operations queue up
  instead of deadlocking;
- every operation has an idempotency key: replaying it changes nothing and
  returns False. The key is checked after the locks are taken, so two
  identical concurrent calls cannot both apply; the UNIQUE constraint on
  ledger_entries.idempotency_key is the last line of defence;
- a stake is always locked for a match (status WAITING or ACTIVE); a refund
  or a settlement reads the locked amount back from the ledger instead of
  trusting the caller.

The functions never commit: the caller owns the transaction, e.g.

    async with session.begin():
        await wallet.lock_stake(session, user_id, match_id, 1_000)
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.finance.pot import Prize, Settlement, settle
from app.models import (
    PLATFORM_USERNAME,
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

_BALANCE_FIELD = {
    LedgerAccount.AVAILABLE: "available_balance",
    LedgerAccount.LOCKED: "locked_balance",
    LedgerAccount.BONUS: "bonus_balance",
    LedgerAccount.WITHDRAWAL_HOLD: "withdrawal_hold",
}


class WalletError(Exception):
    """Base class: the operation was refused and nothing was written."""


class WalletNotFoundError(WalletError):
    pass


class InsufficientFundsError(WalletError):
    pass


class InvalidOperationError(WalletError):
    pass


# --- Keys ---------------------------------------------------------------------


def lock_key(match_id: uuid.UUID, user_id: int) -> str:
    return f"match:{match_id}:lock:{user_id}"


def refund_key(match_id: uuid.UUID, user_id: int) -> str:
    return f"match:{match_id}:refund:{user_id}"


def settle_key(match_id: uuid.UUID) -> str:
    return f"match:{match_id}:settle"


# --- Public operations --------------------------------------------------------


async def adjust(
    session: AsyncSession,
    user_id: int,
    amount: int,
    *,
    idempotency_key: str,
    reason: str,
    admin_id: int | None = None,
    account: LedgerAccount = LedgerAccount.AVAILABLE,
) -> bool:
    """Admin correction (ADJUSTMENT): credit (> 0) or debit (< 0), reason mandatory."""
    if amount == 0:
        raise InvalidOperationError("adjustment amount must not be 0")
    if not reason.strip():
        raise InvalidOperationError("an adjustment needs a reason")
    wallets = await _lock_wallets(session, [user_id])
    key = f"adjust:{idempotency_key}"
    if await _already_applied(session, key):
        return False
    _post(
        session,
        wallets[user_id],
        account,
        LedgerEntryType.ADJUSTMENT,
        amount,
        key,
        metadata={"reason": reason, "admin_id": admin_id},
    )
    return True


async def lock_stake(session: AsyncSession, user_id: int, match_id: uuid.UUID, amount: int) -> bool:
    """STAKE_LOCK: move the stake from available to locked, for one match."""
    if amount <= 0:
        raise InvalidOperationError("stake must be > 0")
    match = await _lock_match(session, match_id)
    if match.mode is not MatchMode.PAID:
        raise InvalidOperationError("practice matches have no stake")
    if match.status not in (MatchStatus.WAITING, MatchStatus.ACTIVE):
        raise InvalidOperationError(f"cannot lock a stake on a {match.status} match")
    wallets = await _lock_wallets(session, [user_id])
    key = lock_key(match_id, user_id)
    if await _already_applied(session, f"{key}:{LedgerAccount.LOCKED}"):
        return False
    _move(
        session,
        wallets[user_id],
        LedgerEntryType.STAKE_LOCK,
        LedgerAccount.AVAILABLE,
        LedgerAccount.LOCKED,
        amount,
        key,
        match_id,
    )
    return True


async def refund_stake(session: AsyncSession, user_id: int, match_id: uuid.UUID) -> bool:
    """STAKE_REFUND: give the locked stake back in full, no commission."""
    match = await _lock_match(session, match_id)
    if match.status is MatchStatus.FINISHED:
        raise InvalidOperationError("the match is already settled")
    wallets = await _lock_wallets(session, [user_id])
    return await _refund(session, wallets[user_id], match_id)


async def cancel_match(session: AsyncSession, match_id: uuid.UUID, reason: str) -> int:
    """Server cancellation or WAITING timeout: refund every locked stake, status CANCELLED.

    Returns the number of stakes refunded by this call.
    """
    match = await _lock_match(session, match_id)
    if match.status is MatchStatus.FINISHED:
        raise InvalidOperationError("the match is already settled")
    user_ids = await _locked_users(session, match_id)
    wallets = await _lock_wallets(session, user_ids)
    refunded = 0
    for user_id in sorted(user_ids):
        refunded += await _refund(session, wallets[user_id], match_id)
    if match.status is not MatchStatus.CANCELLED:
        match.status = MatchStatus.CANCELLED
        match.cancel_reason = reason
        match.ended_at = datetime.now(UTC)
    return refunded


async def settle_match(
    session: AsyncSession, match_id: uuid.UUID, prizes: Iterable[Prize]
) -> Settlement | None:
    """Pay a decided match in one transaction; None if it was already settled.

    ``prizes`` refer to seat numbers (match_players.seat_number). For each
    player: STAKE_SETTLE takes the stake out of locked; winners get
    WIN_PAYOUT on available; PLATFORM gets the COMMISSION. The match becomes
    FINISHED.
    """
    prizes = list(prizes)
    match = await _lock_match(session, match_id)
    if match.status is MatchStatus.FINISHED:
        return None
    if match.status is not MatchStatus.ACTIVE:
        raise InvalidOperationError(f"only an ACTIVE match can be settled, not {match.status}")

    players = list(
        await session.scalars(
            select(MatchPlayer)
            .where(MatchPlayer.match_id == match_id)
            .order_by(MatchPlayer.seat_number)
        )
    )
    if len(players) < 2:
        raise InvalidOperationError("a match needs at least 2 players")

    if match.mode is MatchMode.PRACTICE:
        stakes = {p.seat_number: 0 for p in players}
    else:
        stakes = await _verified_stakes(session, match, players)
    result = settle(stakes, match.commission_bps, prizes)

    if match.mode is MatchMode.PAID:
        platform_id = await _platform_id(session)
        user_ids = [p.user_id for p in players if p.user_id is not None]
        wallets = await _lock_wallets(session, [*user_ids, platform_id])
        base = settle_key(match_id)
        for p in players:
            if p.user_id is None:  # pragma: no cover - rejected by _verified_stakes
                raise InvalidOperationError("bots never play paid matches")
            wallet = wallets[p.user_id]
            stake = stakes[p.seat_number]
            _post(
                session,
                wallet,
                LedgerAccount.LOCKED,
                LedgerEntryType.STAKE_SETTLE,
                -stake,
                f"{base}:{p.user_id}:stake",
                match_id,
            )
            payout = result.payouts[p.seat_number]
            if payout:
                _post(
                    session,
                    wallet,
                    LedgerAccount.AVAILABLE,
                    LedgerEntryType.WIN_PAYOUT,
                    payout,
                    f"{base}:{p.user_id}:payout",
                    match_id,
                )
        if result.commission:
            _post(
                session,
                wallets[platform_id],
                LedgerAccount.AVAILABLE,
                LedgerEntryType.COMMISSION,
                result.commission,
                base,
                match_id,
            )

    for p in players:
        p.payout_amount = result.payouts[p.seat_number]
        if p.result is None:
            p.result = PlayerResult.WIN if p.payout_amount > 0 else PlayerResult.LOSS
    match.total_pot = result.total_pot
    match.commission_amount = result.commission
    match.status = MatchStatus.FINISHED
    match.ended_at = datetime.now(UTC)
    await session.flush()
    return result


# --- Internals ------------------------------------------------------------------


async def _lock_match(session: AsyncSession, match_id: uuid.UUID) -> Match:
    match = await session.scalar(
        select(Match)
        .where(Match.id == match_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if match is None:
        raise InvalidOperationError(f"match {match_id} not found")
    return match


async def _lock_wallets(session: AsyncSession, user_ids: Iterable[int]) -> dict[int, Wallet]:
    """Lock the wallets in ascending user_id order (the global lock order, §7)."""
    wanted = sorted(set(user_ids))
    rows = await session.scalars(
        select(Wallet)
        .where(Wallet.user_id.in_(wanted))
        .order_by(Wallet.user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    wallets = {w.user_id: w for w in rows}
    missing = set(wanted) - set(wallets)
    if missing:
        raise WalletNotFoundError(f"no wallet for users {sorted(missing)}")
    return wallets


async def _already_applied(session: AsyncSession, key: str) -> bool:
    """True if the ledger row with this exact idempotency key exists (indexed lookup)."""
    found = await session.scalar(
        select(LedgerEntry.id).where(LedgerEntry.idempotency_key == key).limit(1)
    )
    return found is not None


async def _locked_amount(session: AsyncSession, match_id: uuid.UUID, user_id: int) -> int | None:
    entry = await session.scalar(
        select(LedgerEntry).where(
            LedgerEntry.idempotency_key == f"{lock_key(match_id, user_id)}:LOCKED"
        )
    )
    return entry.amount if entry else None


async def _locked_users(session: AsyncSession, match_id: uuid.UUID) -> list[int]:
    rows = await session.scalars(
        select(LedgerEntry.user_id).where(
            LedgerEntry.match_id == match_id,
            LedgerEntry.type == LedgerEntryType.STAKE_LOCK,
            LedgerEntry.account == LedgerAccount.LOCKED,
        )
    )
    return list(rows)


async def _refund(session: AsyncSession, wallet: Wallet, match_id: uuid.UUID) -> bool:
    key = refund_key(match_id, wallet.user_id)
    if await _already_applied(session, f"{key}:{LedgerAccount.AVAILABLE}"):
        return False
    amount = await _locked_amount(session, match_id, wallet.user_id)
    if amount is None:
        raise InvalidOperationError(f"user {wallet.user_id} has no stake on match {match_id}")
    _move(
        session,
        wallet,
        LedgerEntryType.STAKE_REFUND,
        LedgerAccount.LOCKED,
        LedgerAccount.AVAILABLE,
        amount,
        key,
        match_id,
    )
    return True


async def _verified_stakes(
    session: AsyncSession, match: Match, players: Sequence[MatchPlayer]
) -> dict[int, int]:
    """Stake of each seat, read back from the ledger and checked against match_players."""
    stakes: dict[int, int] = {}
    for p in players:
        if p.is_bot or p.user_id is None:
            raise InvalidOperationError("bots never play paid matches")
        if await _already_applied(
            session, f"{refund_key(match.id, p.user_id)}:{LedgerAccount.AVAILABLE}"
        ):
            raise InvalidOperationError(f"user {p.user_id} was refunded on this match")
        locked = await _locked_amount(session, match.id, p.user_id)
        if locked is None or locked != p.stake_amount:
            raise InvalidOperationError(
                f"seat {p.seat_number}: locked {locked} Ar, expected {p.stake_amount} Ar"
            )
        stakes[p.seat_number] = locked
    return stakes


async def _platform_id(session: AsyncSession) -> int:
    platform_id = await session.scalar(select(User.id).where(User.username == PLATFORM_USERNAME))
    if platform_id is None:
        raise WalletNotFoundError("PLATFORM account missing: run the migrations")
    return platform_id


def _move(
    session: AsyncSession,
    wallet: Wallet,
    entry_type: LedgerEntryType,
    source: LedgerAccount,
    target: LedgerAccount,
    amount: int,
    key: str,
    match_id: uuid.UUID | None = None,
) -> None:
    """Move ``amount`` between two balances of one wallet: two ledger rows."""
    _post(session, wallet, source, entry_type, -amount, f"{key}:{source}", match_id)
    _post(session, wallet, target, entry_type, amount, f"{key}:{target}", match_id)


def _post(
    session: AsyncSession,
    wallet: Wallet,
    account: LedgerAccount,
    entry_type: LedgerEntryType,
    amount: int,
    key: str,
    match_id: uuid.UUID | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """Apply a signed amount to one balance and write its ledger row."""
    if amount == 0:
        return
    field = _BALANCE_FIELD[account]
    after: int = getattr(wallet, field) + amount
    if after < 0:
        raise InsufficientFundsError(
            f"user {wallet.user_id}: {field} would become {after} Ar ({entry_type})"
        )
    setattr(wallet, field, after)
    wallet.version += 1
    wallet.updated_at = func.now()
    session.add(
        LedgerEntry(
            user_id=wallet.user_id,
            account=account,
            type=entry_type,
            amount=amount,
            balance_after=after,
            match_id=match_id,
            idempotency_key=key,
            metadata_json=dict(metadata) if metadata else None,
        )
    )

"""Database-level guarantees of the financial schema (cahier des charges §9, §10)."""

import uuid

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models import (
    PLATFORM_USERNAME,
    Base,
    LedgerAccount,
    LedgerEntry,
    LedgerEntryType,
    User,
    UserRole,
    Wallet,
)


async def _player(session: AsyncSession, name: str = "rakoto") -> User:
    user = User(username=name, phone=f"+26134{abs(hash(name)) % 10**7:07d}")
    session.add(user)
    await session.flush()
    session.add(Wallet(user_id=user.id))
    await session.flush()
    return user


async def test_models_match_migrations(engine: AsyncEngine) -> None:
    def diff(conn: Connection) -> list[object]:
        return list(compare_metadata(MigrationContext.configure(conn), Base.metadata))

    async with engine.connect() as conn:
        assert await conn.run_sync(diff) == []


async def test_platform_account_exists_with_wallet(session: AsyncSession) -> None:
    platform = await session.scalar(select(User).where(User.username == PLATFORM_USERNAME))
    assert platform is not None
    assert platform.role is UserRole.SYSTEM
    assert platform.phone is None
    wallet = await session.get(Wallet, platform.id)
    assert wallet is not None
    assert wallet.currency == "MGA"


async def test_player_requires_phone(session: AsyncSession) -> None:
    session.add(User(username="sans_numero"))
    with pytest.raises(IntegrityError, match="ck_users_phone_required"):
        await session.flush()


@pytest.mark.parametrize(
    "column",
    ["available_balance", "locked_balance", "bonus_balance", "withdrawal_hold"],
)
async def test_wallet_balances_cannot_go_negative(session: AsyncSession, column: str) -> None:
    user = await _player(session)
    with pytest.raises(IntegrityError, match="non_negative"):
        await session.execute(
            text(f"UPDATE wallets SET {column} = -1 WHERE user_id = :id"),  # noqa: S608
            {"id": user.id},
        )


async def test_unknown_enum_value_rejected_by_database(session: AsyncSession) -> None:
    user = await _player(session)
    with pytest.raises(IntegrityError, match="ck_users_user_role"):
        await session.execute(
            text("UPDATE users SET role = 'root' WHERE id = :id"), {"id": user.id}
        )


async def _entry(session: AsyncSession, user: User, key: str) -> LedgerEntry:
    entry = LedgerEntry(
        user_id=user.id,
        account=LedgerAccount.AVAILABLE,
        type=LedgerEntryType.ADJUSTMENT,
        amount=1_000,
        balance_after=1_000,
        idempotency_key=key,
        metadata_json={"reason": "test"},
    )
    session.add(entry)
    await session.flush()
    return entry


async def test_ledger_idempotency_key_is_unique(session: AsyncSession) -> None:
    user = await _player(session)
    await _entry(session, user, "test:1")
    with pytest.raises(IntegrityError, match="uq_ledger_entries_idempotency_key"):
        await _entry(session, user, "test:1")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger_entries SET amount = 999999",
        "DELETE FROM ledger_entries",
        "TRUNCATE ledger_entries",
    ],
)
async def test_ledger_is_append_only(session: AsyncSession, statement: str) -> None:
    user = await _player(session)
    await _entry(session, user, f"test:{uuid.uuid4()}")
    with pytest.raises(DBAPIError, match="append-only"):
        await session.execute(text(statement))


async def test_ledger_rejects_zero_amount(session: AsyncSession) -> None:
    user = await _player(session)
    session.add(
        LedgerEntry(
            user_id=user.id,
            account=LedgerAccount.AVAILABLE,
            type=LedgerEntryType.ADJUSTMENT,
            amount=0,
            balance_after=0,
            idempotency_key="test:zero",
        )
    )
    with pytest.raises(IntegrityError, match="ck_ledger_entries_amount_non_zero"):
        await session.flush()

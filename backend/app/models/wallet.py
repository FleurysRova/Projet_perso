"""Wallets, ledger and payment requests (cahier des charges §7 and §9).

All amounts are whole Ariary in BIGINT: no float anywhere.

The ledger has one row per movement of one balance (column ``account``).
A STAKE_LOCK therefore writes two rows: -stake on AVAILABLE, +stake on
LOCKED. This lets the reconciliation job check, balance by balance and user
by user, that ``SUM(ledger.amount) = wallet balance``. ledger_entries is
append-only: a trigger installed by the migration rejects UPDATE, DELETE
and TRUNCATE whatever the database role.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import (
    LedgerAccount,
    LedgerEntryType,
    PaymentDirection,
    PaymentStatus,
    str_enum,
)

CURRENCY = "MGA"


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("available_balance >= 0", name="available_non_negative"),
        CheckConstraint("locked_balance >= 0", name="locked_non_negative"),
        CheckConstraint("bonus_balance >= 0", name="bonus_non_negative"),
        CheckConstraint("withdrawal_hold >= 0", name="withdrawal_hold_non_negative"),
        CheckConstraint(f"currency = '{CURRENCY}'", name="currency_mga"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    available_balance: Mapped[int] = mapped_column(BigInteger, server_default="0")
    locked_balance: Mapped[int] = mapped_column(BigInteger, server_default="0")
    bonus_balance: Mapped[int] = mapped_column(BigInteger, server_default="0")
    withdrawal_hold: Mapped[int] = mapped_column(BigInteger, server_default="0")
    currency: Mapped[str] = mapped_column(String(3), server_default=CURRENCY)
    version: Mapped[int] = mapped_column(BigInteger, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class PaymentRequest(Base):
    __tablename__ = "payment_requests"
    __table_args__ = (
        UniqueConstraint("provider", "provider_ref"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("fee >= 0", name="fee_non_negative"),
        Index("ix_payment_requests_status_created_at", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    direction: Mapped[PaymentDirection] = mapped_column(
        str_enum(PaymentDirection, "payment_direction")
    )
    provider: Mapped[str] = mapped_column(String(32))
    amount: Mapped[int] = mapped_column(BigInteger)
    fee: Mapped[int] = mapped_column(BigInteger, server_default="0")
    msisdn: Mapped[str] = mapped_column(String(20))
    status: Mapped[PaymentStatus] = mapped_column(
        str_enum(PaymentStatus, "payment_status"), server_default=PaymentStatus.PENDING.value
    )
    provider_ref: Mapped[str | None] = mapped_column(String(128))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        CheckConstraint("balance_after >= 0", name="balance_after_non_negative"),
        Index("ix_ledger_entries_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    account: Mapped[LedgerAccount] = mapped_column(str_enum(LedgerAccount, "ledger_account"))
    type: Mapped[LedgerEntryType] = mapped_column(str_enum(LedgerEntryType, "ledger_entry_type"))
    amount: Mapped[int] = mapped_column(BigInteger)  # signed
    balance_after: Mapped[int] = mapped_column(BigInteger)
    match_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("matches.id"), index=True)
    payment_request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("payment_requests.id"), index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    metadata_json: Mapped[dict[str, Any] | None]

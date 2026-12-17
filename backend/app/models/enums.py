"""Closed value sets, stored as VARCHAR + CHECK (not PostgreSQL ENUM types).

A CHECK constraint is easier to evolve in a migration than a native ENUM.
"""

from enum import StrEnum

from sqlalchemy import Enum


class UserRole(StrEnum):
    PLAYER = "player"
    ADMIN = "admin"
    SUPPORT = "support"
    SYSTEM = "system"


class KycLevel(StrEnum):
    N0 = "N0"
    N1 = "N1"
    N2 = "N2"


class LedgerAccount(StrEnum):
    """Which balance of the wallet a ledger entry moves (one entry per balance)."""

    AVAILABLE = "AVAILABLE"
    LOCKED = "LOCKED"
    BONUS = "BONUS"
    WITHDRAWAL_HOLD = "WITHDRAWAL_HOLD"


class LedgerEntryType(StrEnum):
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL_HOLD = "WITHDRAWAL_HOLD"
    WITHDRAWAL = "WITHDRAWAL"
    WITHDRAWAL_RELEASE = "WITHDRAWAL_RELEASE"
    STAKE_LOCK = "STAKE_LOCK"
    STAKE_REFUND = "STAKE_REFUND"
    STAKE_SETTLE = "STAKE_SETTLE"
    WIN_PAYOUT = "WIN_PAYOUT"
    COMMISSION = "COMMISSION"
    BONUS_GRANT = "BONUS_GRANT"
    BONUS_CONVERSION = "BONUS_CONVERSION"
    BONUS_EXPIRY = "BONUS_EXPIRY"
    ADJUSTMENT = "ADJUSTMENT"


class PaymentDirection(StrEnum):
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"


class PaymentStatus(StrEnum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class MatchMode(StrEnum):
    PAID = "PAID"
    PRACTICE = "PRACTICE"


class MatchStatus(StrEnum):
    WAITING = "WAITING"
    ACTIVE = "ACTIVE"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"


class PlayerResult(StrEnum):
    WIN = "WIN"
    LOSS = "LOSS"
    DRAW = "DRAW"
    FORFEIT = "FORFEIT"
    REFUNDED = "REFUNDED"


class SanctionType(StrEnum):
    MUTE = "MUTE"
    BAN = "BAN"
    WITHDRAWAL_BLOCK = "WITHDRAWAL_BLOCK"


class ReportStatus(StrEnum):
    OPEN = "OPEN"
    ACTIONED = "ACTIONED"  # a moderator deleted the message or sanctioned its author
    DISMISSED = "DISMISSED"


def str_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    """VARCHAR column restricted by a named CHECK constraint to the enum's values."""
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(m.value) for m in enum_cls),
        values_callable=lambda cls: [m.value for m in cls],
        validate_strings=True,
    )

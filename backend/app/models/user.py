"""Accounts (cahier des charges §9, table users)."""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import KycLevel, UserRole, str_enum

PLATFORM_USERNAME = "PLATFORM"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        # Only system accounts (PLATFORM) may exist without a phone number.
        CheckConstraint("role = 'system' OR phone IS NOT NULL", name="phone_required"),
        # "Rakoto" and "rakoto" are the same username.
        Index("uq_users_username_lower", text("lower(username)"), unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    phone: Mapped[str | None] = mapped_column(String(20), unique=True)
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(
        str_enum(UserRole, "user_role"), server_default=UserRole.PLAYER.value
    )
    date_of_birth: Mapped[date | None]
    kyc_level: Mapped[KycLevel] = mapped_column(
        str_enum(KycLevel, "kyc_level"), server_default=KycLevel.N0.value
    )
    phone_verified: Mapped[bool] = mapped_column(server_default="false")
    is_banned: Mapped[bool] = mapped_column(server_default="false")
    muted_until: Mapped[datetime | None]
    self_excluded_until: Mapped[datetime | None]
    # Explicit consent to the terms and to the processing of personal data (§2).
    terms_accepted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_login_at: Mapped[datetime | None]


class RefreshToken(Base):
    """30-day refresh token (§8): only its SHA-256 is stored, revocable.

    Rotated on every use. Presenting a token that was already rotated means it
    was stolen or replayed: every token of the user is then revoked.
    """

    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    replaced_by: Mapped[int | None] = mapped_column(BigInteger)

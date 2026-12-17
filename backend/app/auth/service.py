"""Registration, login and token lifecycle (cahier des charges §2, §8, §10).

- Registration needs a phone verified by OTP, a declared age of 18 or more
  and an explicit consent; the account starts at KYC level N0 (practice only).
- Login: phone number or username + password, limited to 5 attempts per
  15 minutes per account (and a wider limit per IP).
- Access token: JWT, 15 min. Refresh token: opaque, 30 days, stored hashed,
  rotated on each use; replaying an old one revokes every session of the user.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.otp import OtpPurpose, verify_code
from app.core import ratelimit
from app.core.config import Settings
from app.core.phone import InvalidPhoneError, normalize_phone
from app.core.security import (
    create_access_token,
    hash_password,
    new_opaque_token,
    token_hash,
    verify_password,
)
from app.models import KycLevel, RefreshToken, User, UserRole, Wallet

MIN_AGE = 18
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
PASSWORD_MIN, PASSWORD_MAX = 8, 128
LOGIN_PER_ACCOUNT = ratelimit.Limit(max_hits=5, window_s=15 * 60)  # §10
LOGIN_PER_IP = ratelimit.Limit(max_hits=50, window_s=15 * 60)


class AuthError(Exception):
    """Refused; ``code`` is a stable machine-readable reason for the client."""

    code = "auth_error"

    def __init__(self, code: str | None = None) -> None:
        super().__init__(code or self.code)
        if code:
            self.code = code


class ValidationFailedError(AuthError):
    code = "invalid_input"


class ConflictError(AuthError):
    code = "already_exists"


class InvalidCredentialsError(AuthError):
    code = "invalid_credentials"


class InvalidRefreshTokenError(AuthError):
    code = "invalid_refresh_token"


class AccountBannedError(AuthError):
    code = "account_banned"


class RateLimitedError(AuthError):
    code = "too_many_attempts"

    def __init__(self, retry_after_s: int) -> None:
        super().__init__()
        self.retry_after_s = retry_after_s


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int  # seconds of validity of the access token


@dataclass(frozen=True, slots=True)
class Registration:
    phone: str
    code: str
    username: str
    password: str
    date_of_birth: date
    accept_terms: bool


def age_on(birth: date, today: date) -> int:
    return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))


def check_registration(data: Registration, today: date) -> str:
    """Validate the form; returns the normalised phone number."""
    try:
        phone = normalize_phone(data.phone)
    except InvalidPhoneError as exc:
        raise ValidationFailedError("invalid_phone") from exc
    if not USERNAME_RE.fullmatch(data.username):
        raise ValidationFailedError("invalid_username")
    if not PASSWORD_MIN <= len(data.password) <= PASSWORD_MAX:
        raise ValidationFailedError("invalid_password")
    if age_on(data.date_of_birth, today) < MIN_AGE:
        raise ValidationFailedError("underage")
    if data.date_of_birth.year < 1900:
        raise ValidationFailedError("invalid_date_of_birth")
    if not data.accept_terms:
        raise ValidationFailedError("terms_not_accepted")
    return phone


async def phone_registered(session: AsyncSession, phone: str) -> bool:
    return (await session.scalar(select(User.id).where(User.phone == phone))) is not None


async def register(
    session: AsyncSession, redis: "Redis", settings: Settings, data: Registration
) -> TokenPair:
    phone = check_registration(data, datetime.now(UTC).date())
    if await phone_registered(session, phone):
        raise ConflictError("phone_taken")
    if await session.scalar(
        select(User.id).where(func.lower(User.username) == data.username.lower())
    ):
        raise ConflictError("username_taken")
    # The code is checked last: a form error does not burn it.
    if not await verify_code(redis, settings, phone, OtpPurpose.REGISTER, data.code):
        raise ValidationFailedError("invalid_code")

    user = User(
        username=data.username,
        phone=phone,
        password_hash=await hash_password(data.password),
        role=UserRole.PLAYER,
        date_of_birth=data.date_of_birth,
        kyc_level=KycLevel.N0,
        phone_verified=True,
        terms_accepted_at=datetime.now(UTC),
        last_login_at=datetime.now(UTC),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:  # same phone or username registered meanwhile
        raise ConflictError() from exc
    session.add(Wallet(user_id=user.id))
    return await issue_tokens(session, settings, user)


async def login(
    session: AsyncSession,
    redis: "Redis",
    settings: Settings,
    identifier: str,
    password: str,
    client_ip: str,
) -> TokenPair:
    try:
        lookup = User.phone == normalize_phone(identifier)
        account_key = normalize_phone(identifier)
    except InvalidPhoneError:
        lookup = func.lower(User.username) == identifier.strip().lower()
        account_key = identifier.strip().lower()

    for key, limit in (
        (f"login:ip:{client_ip}", LOGIN_PER_IP),
        (f"login:account:{account_key}", LOGIN_PER_ACCOUNT),
    ):
        decision = await ratelimit.hit(redis, key, limit)
        if not decision.allowed:
            raise RateLimitedError(decision.retry_after_s)

    user = await session.scalar(select(User).where(lookup, User.role != UserRole.SYSTEM))
    # Always run the slow hash check, so timing does not reveal unknown accounts.
    if not await verify_password(user.password_hash if user else None, password) or not user:
        raise InvalidCredentialsError()
    if user.is_banned:
        raise AccountBannedError()

    await ratelimit.reset(redis, f"login:account:{account_key}")
    user.last_login_at = datetime.now(UTC)
    return await issue_tokens(session, settings, user)


async def issue_tokens(session: AsyncSession, settings: Settings, user: User) -> TokenPair:
    refresh = new_opaque_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=token_hash(refresh),
            expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_ttl_days),
        )
    )
    await session.flush()
    return TokenPair(
        access_token=create_access_token(settings, user.id, user.role.value),
        refresh_token=refresh,
        expires_in=settings.access_token_ttl_s,
    )


async def refresh_tokens(session: AsyncSession, settings: Settings, token: str) -> TokenPair:
    """Rotate: the presented token is revoked and replaced by a new one.

    Commits by itself when a replay is detected, so that the revocation of
    every session survives the error.
    """
    current = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash(token)).with_for_update()
    )
    now = datetime.now(UTC)
    if current is None or current.expires_at <= now:
        raise InvalidRefreshTokenError()
    if current.revoked_at is not None:
        await revoke_all(session, current.user_id)
        await session.commit()
        raise InvalidRefreshTokenError("refresh_token_reused")

    user = await session.get(User, current.user_id)
    if user is None or user.is_banned:
        raise InvalidRefreshTokenError()
    current.revoked_at = now
    pair = await issue_tokens(session, settings, user)
    current.replaced_by = await session.scalar(
        select(RefreshToken.id).where(RefreshToken.token_hash == token_hash(pair.refresh_token))
    )
    return pair


async def logout(session: AsyncSession, token: str) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == token_hash(token), RefreshToken.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )


async def revoke_all(session: AsyncSession, user_id: int) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )

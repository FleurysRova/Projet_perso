"""One-time codes sent by SMS (cahier des charges §10).

Used for registration, phone change and each withdrawal. A code:
- has 6 digits, drawn with ``secrets``;
- lives 5 minutes in Redis, stored as an HMAC (never in clear);
- allows 5 wrong guesses, then is destroyed;
- is single use, even with two simultaneous correct submissions.
Sending is limited per phone (one per minute, five per hour) and per IP.
"""

import hashlib
import hmac
import logging
import secrets
from enum import StrEnum
from typing import Protocol

from redis.asyncio import Redis

from app.core import ratelimit
from app.core.config import Settings
from app.core.phone import mask_phone

logger = logging.getLogger(__name__)

CODE_TTL_S = 5 * 60
MAX_ATTEMPTS = 5
PER_PHONE_COOLDOWN = ratelimit.Limit(max_hits=1, window_s=60)
PER_PHONE_HOURLY = ratelimit.Limit(max_hits=5, window_s=3600)
PER_IP_HOURLY = ratelimit.Limit(max_hits=20, window_s=3600)


class OtpPurpose(StrEnum):
    REGISTER = "register"
    CHANGE_PHONE = "change_phone"
    WITHDRAWAL = "withdrawal"


class OtpRateLimitedError(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"retry in {retry_after_s} s")
        self.retry_after_s = retry_after_s


class SmsSender(Protocol):
    async def send(self, phone: str, message: str) -> None: ...


class ConsoleSms:
    """Development sender: the message goes to the logs. Refused in production."""

    async def send(self, phone: str, message: str) -> None:
        logger.warning("SMS (console, dev only)", extra={"to": phone, "sms": message})


def sms_sender(settings: Settings) -> SmsSender:
    if settings.sms_provider == "console":
        return ConsoleSms()
    raise NotImplementedError(settings.sms_provider)  # pragma: no cover


def _key(purpose: OtpPurpose, phone: str) -> str:
    return f"otp:{purpose}:{phone}"


def _digest(settings: Settings, purpose: OtpPurpose, phone: str, code: str) -> str:
    secret = settings.jwt_secret.get_secret_value().encode()
    return hmac.new(secret, f"{purpose}:{phone}:{code}".encode(), hashlib.sha256).hexdigest()


async def request_code(
    redis: "Redis",
    settings: Settings,
    sms: SmsSender,
    phone: str,
    purpose: OtpPurpose,
    client_ip: str,
    *,
    send: bool = True,
) -> None:
    """Create a code and send it. ``send=False`` applies every limit but sends
    nothing: used when the request must not reveal whether an account exists."""
    for key, limit in (
        (f"otp:ip:{client_ip}", PER_IP_HOURLY),
        (f"otp:cooldown:{phone}", PER_PHONE_COOLDOWN),
        (f"otp:hourly:{phone}", PER_PHONE_HOURLY),
    ):
        decision = await ratelimit.hit(redis, key, limit)
        if not decision.allowed:
            raise OtpRateLimitedError(decision.retry_after_s)
    if not send:
        return

    code = f"{secrets.randbelow(10**6):06d}"
    key = _key(purpose, phone)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(key)
        pipe.hset(key, mapping={"digest": _digest(settings, purpose, phone, code), "attempts": 0})
        pipe.expire(key, CODE_TTL_S)
        await pipe.execute()
    await sms.send(phone, f"PvP Ariary : votre code est {code}. Il expire dans 5 min.")
    logger.info("otp sent", extra={"phone": mask_phone(phone), "purpose": str(purpose)})


async def verify_code(
    redis: "Redis", settings: Settings, phone: str, purpose: OtpPurpose, code: str
) -> bool:
    key = _key(purpose, phone)
    attempts = await redis.hincrby(key, "attempts", 1)
    digest = await redis.hget(key, "digest")  # str: the client uses decode_responses
    if digest is None:  # no code, expired, or the HINCRBY above created an empty hash
        await redis.delete(key)
        return False
    if attempts > MAX_ATTEMPTS:
        await redis.delete(key)
        return False
    if not hmac.compare_digest(str(digest), _digest(settings, purpose, phone, code)):
        return False
    # Single use: of two simultaneous correct submissions, only one deletes the key.
    return bool(await redis.delete(key))

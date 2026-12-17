"""Fixed-window rate limiting in Redis, shared by every API worker.

Used for logins (5 attempts / 15 min, §10), OTP sending and, later, chat
messages. A fixed window is enough here: the goal is to stop brute force
and spam, not to shape traffic precisely.
"""

from dataclasses import dataclass

from redis.asyncio import Redis


@dataclass(frozen=True, slots=True)
class Limit:
    max_hits: int
    window_s: int


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    retry_after_s: int


async def hit(redis: "Redis", key: str, limit: Limit) -> Decision:
    """Count one hit on ``key``; refuse once ``limit.max_hits`` is passed in the window."""
    full_key = f"ratelimit:{key}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(full_key)
        pipe.expire(full_key, limit.window_s, nx=True)
        pipe.ttl(full_key)
        count, _, ttl = await pipe.execute()
    allowed = int(count) <= limit.max_hits
    return Decision(allowed=allowed, retry_after_s=0 if allowed else max(int(ttl), 1))


async def reset(redis: "Redis", key: str) -> None:
    await redis.delete(f"ratelimit:{key}")

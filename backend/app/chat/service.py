"""Posting to the Chat Global and the game chats, and reading their history (§8, §10).

Path of a message:
1. rate limit: 1 message per 1.5 s per user, shared by every worker (Redis);
2. content rules (app.chat.filters): length, links, phone numbers, words;
3. author checks in PostgreSQL: banned, muted, KYC N1 for the Chat Global;
4. stored in chat_messages, pushed on the channel's Redis history list
   (the 50 latest), then published through Pub/Sub to every worker.

The rate limit comes first so that a spammer costs one Redis command per
message, never a database query.

The history cache is filled from PostgreSQL when it is missing (Redis
restarted, or a moderator deleted a message and dropped the cache). Posts
only push onto an existing list (LPUSHX), so a list is never partial. One
rare race remains: a message posted while the list is being rebuilt can be
missing from the cache (never from the database) until 50 newer messages
push the gap out. Acceptable for a chat (§8).
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.chat.filters import ChatRejectedError, ContentPolicy, clean
from app.core.config import get_settings
from app.models import ChatMessage, KycLevel, User
from app.realtime.channels import GLOBAL_CHAT, is_chat_channel
from app.realtime.manager import ConnectionManager

RATE_INTERVAL_MS = 1500
HISTORY_SIZE = 50


class ChatRateLimitedError(ChatRejectedError):
    def __init__(self, retry_after_ms: int) -> None:
        super().__init__("rate_limited")
        self.retry_after_ms = retry_after_ms


class ChatMutedError(ChatRejectedError):
    def __init__(self, until: datetime) -> None:
        super().__init__("muted")
        self.until = until


@lru_cache
def default_policy() -> ContentPolicy:
    settings = get_settings()
    return ContentPolicy.build(settings.chat_allowed_domain_list, settings.chat_banned_word_list)


def storage_name(channel: str) -> str:
    """WebSocket channel -> name stored in chat_messages (§9): chat:game:ludo -> game:ludo."""
    return channel.removeprefix("chat:")


def _history_key(channel: str) -> str:
    return f"chat:history:{channel}"


@dataclass(frozen=True, slots=True)
class PostedMessage:
    id: int
    channel: str
    user_id: int
    username: str
    content: str
    created_at: datetime

    def to_event(self) -> dict[str, Any]:
        return {
            "kind": "chat_message",
            "id": self.id,
            "channel": self.channel,
            "user_id": self.user_id,
            "username": self.username,
            "content": self.content,
            "created_at": self.created_at.isoformat(),
        }


async def post(
    sessions: async_sessionmaker[AsyncSession],
    redis: "Redis",
    manager: ConnectionManager,
    user_id: int,
    channel: str,
    content: object,
    policy: ContentPolicy | None = None,
) -> PostedMessage:
    if not is_chat_channel(channel):
        raise ChatRejectedError("forbidden_channel")
    if not isinstance(content, str):
        raise ChatRejectedError("invalid_message")

    rate_key = f"chat:rate:{user_id}"
    if not await redis.set(rate_key, 1, nx=True, px=RATE_INTERVAL_MS):
        raise ChatRateLimitedError(max(int(await redis.pttl(rate_key)), 1))

    text = clean(content, policy or default_policy())

    now = datetime.now(UTC)
    async with sessions() as session, session.begin():
        user = await session.get(User, user_id)
        if user is None or user.is_banned:
            raise ChatRejectedError("account_banned")
        if user.muted_until is not None and user.muted_until > now:
            raise ChatMutedError(user.muted_until)
        if channel == GLOBAL_CHAT and user.kyc_level == KycLevel.N0:
            raise ChatRejectedError("kyc_required")
        row = ChatMessage(
            channel=storage_name(channel), user_id=user_id, content=text, created_at=now
        )
        session.add(row)
        await session.flush()
        message = PostedMessage(row.id, channel, user_id, user.username, text, now)

    event = message.to_event()
    async with redis.pipeline(transaction=True) as pipe:
        pipe.lpushx(_history_key(channel), json.dumps(event))
        pipe.ltrim(_history_key(channel), 0, HISTORY_SIZE - 1)
        await pipe.execute()
    await manager.publish(channel, event)
    return message


async def history(
    sessions: async_sessionmaker[AsyncSession], redis: "Redis", channel: str
) -> list[dict[str, Any]]:
    """The latest messages of a chat channel, oldest first."""
    if not is_chat_channel(channel):
        raise ChatRejectedError("forbidden_channel")
    key = _history_key(channel)
    cached = await redis.lrange(key, 0, HISTORY_SIZE - 1)
    if cached:
        return [json.loads(item) for item in reversed(cached)]

    async with sessions() as session:
        rows = (
            await session.execute(
                select(ChatMessage, User.username)
                .join(User, User.id == ChatMessage.user_id)
                .where(
                    ChatMessage.channel == storage_name(channel),
                    ChatMessage.is_deleted.is_(False),
                )
                .order_by(ChatMessage.id.desc())
                .limit(HISTORY_SIZE)
            )
        ).all()
    events = [
        PostedMessage(m.id, channel, m.user_id, username, m.content, m.created_at).to_event()
        for m, username in reversed(rows)
    ]
    if events:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.delete(key)
            pipe.lpush(key, *(json.dumps(e) for e in events))  # newest ends up first
            await pipe.execute()
    return events


async def drop_history_cache(redis: "Redis", channel: str) -> None:
    """Forget the cached history (after a moderator deletes a message)."""
    await redis.delete(_history_key(channel))

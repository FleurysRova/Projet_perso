"""WebSocket entry point and its one-time tickets (cahier des charges §8).

The JWT never travels in a URL (URLs end up in logs and browser history).
The client first asks for a ticket over authenticated REST, then opens
``/ws/connect?ticket=...`` within 30 seconds. A ticket works once.

Client -> server messages (JSON):
    {"type": "ping"}
    {"type": "subscribe", "channel": "chat:global"}
    {"type": "unsubscribe", "channel": "chat:global"}
    {"type": "chat", "channel": "chat:global", "content": "Salama!"}
Server -> client:
    {"type": "hello", "user_id": 12}
    {"type": "pong"} | {"type": "subscribed", "channel": ...} | {"type": "unsubscribed", ...}
    {"type": "chat_ack", "id": 42}
    {"type": "event", "channel": ..., "data": {...}}
    {"type": "error", "code": ...}  (+ "retry_after_ms" when rate limited,
                                     "until" when muted)
"""

import json
import logging
import secrets
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import CurrentUser, RedisDep
from app.chat import service as chat
from app.chat.filters import ChatRejectedError
from app.models import User
from app.realtime.channels import can_subscribe
from app.realtime.manager import Connection, ConnectionManager

logger = logging.getLogger(__name__)
router = APIRouter()

TICKET_TTL_S = 30
MAX_MESSAGE_BYTES = 4096
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403


class TicketResponse(BaseModel):
    ticket: str
    expires_in: int


@router.post("/api/ws/ticket", tags=["realtime"])
async def create_ticket(user: CurrentUser, redis: RedisDep) -> TicketResponse:
    ticket = secrets.token_urlsafe(24)
    await redis.set(f"ws:ticket:{ticket}", user.id, ex=TICKET_TTL_S)
    return TicketResponse(ticket=ticket, expires_in=TICKET_TTL_S)


async def redeem_ticket(redis: "Redis", ticket: str) -> int | None:
    """Single use: GETDEL is atomic, two sockets cannot share a ticket."""
    if not ticket or len(ticket) > 64:
        return None
    user_id = await redis.getdel(f"ws:ticket:{ticket}")
    return int(user_id) if user_id else None


@router.websocket("/ws/connect")
async def websocket_endpoint(websocket: WebSocket, ticket: str = "") -> None:
    state = websocket.app.state
    redis: Redis = state.redis
    manager: ConnectionManager = state.ws_manager
    sessions: async_sessionmaker[AsyncSession] = state.session_factory

    await websocket.accept()
    user_id = await redeem_ticket(redis, ticket)
    if user_id is None:
        await websocket.close(CLOSE_UNAUTHORIZED, "invalid_ticket")
        return
    async with sessions() as session:
        user = await session.get(User, user_id)
    if user is None or user.is_banned:
        await websocket.close(CLOSE_FORBIDDEN, "account_banned")
        return

    conn = await manager.connect(websocket, user_id)
    conn.send(json.dumps({"type": "hello", "user_id": user_id}))
    try:
        while not conn.closed.is_set():
            raw = await websocket.receive_text()
            await _handle(manager, sessions, redis, conn, raw)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("websocket error", extra={"user_id": user_id})
    finally:
        await manager.disconnect(conn)


async def _handle(
    manager: ConnectionManager,
    sessions: async_sessionmaker[AsyncSession],
    redis: "Redis",
    conn: Connection,
    raw: str,
) -> None:
    def reply(payload: dict[str, Any]) -> None:
        conn.send(json.dumps(payload))

    if len(raw.encode()) > MAX_MESSAGE_BYTES:
        reply({"type": "error", "code": "message_too_large"})
        return
    try:
        message = json.loads(raw)
        kind = message["type"]
    except (ValueError, KeyError, TypeError):
        reply({"type": "error", "code": "invalid_message"})
        return

    if kind == "ping":
        reply({"type": "pong"})
    elif kind in ("subscribe", "unsubscribe"):
        channel = message.get("channel")
        if not isinstance(channel, str) or not can_subscribe(channel):
            reply({"type": "error", "code": "forbidden_channel", "channel": channel})
        elif kind == "subscribe":
            await manager.subscribe(conn, channel)
            reply({"type": "subscribed", "channel": channel})
        else:
            await manager.unsubscribe(conn, channel)
            reply({"type": "unsubscribed", "channel": channel})
    elif kind == "chat":
        await _post_chat(manager, sessions, redis, conn, message, reply)
    else:
        reply({"type": "error", "code": "unknown_type"})


async def _post_chat(
    manager: ConnectionManager,
    sessions: async_sessionmaker[AsyncSession],
    redis: "Redis",
    conn: Connection,
    message: dict[str, Any],
    reply: Callable[[dict[str, Any]], None],
) -> None:
    channel = message.get("channel")
    try:
        posted = await chat.post(
            sessions,
            redis,
            manager,
            conn.user_id,
            channel if isinstance(channel, str) else "",
            message.get("content"),
        )
    except chat.ChatRateLimitedError as exc:
        reply({"type": "error", "code": exc.code, "retry_after_ms": exc.retry_after_ms})
    except chat.ChatMutedError as exc:
        reply({"type": "error", "code": exc.code, "until": exc.until.isoformat()})
    except ChatRejectedError as exc:
        reply({"type": "error", "code": exc.code})
    else:
        reply({"type": "chat_ack", "id": posted.id})

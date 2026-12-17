"""WebSocket connection manager, one per API process, fanned out through Redis Pub/Sub.

Several Uvicorn workers (and later several servers) each hold their own
sockets. A message for a channel is published once in Redis; every process
subscribed to it delivers it to its local sockets. So two players connected
to different workers see the same messages (exit criterion of step 3).

Channels:
- ``chat:global``, ``chat:game:<code>``: chats (see app.realtime.channels);
- ``user:<id>``: private events for one user, on every device.

Each socket has its own bounded send queue and writer task: one slow phone
on 3G never delays the others. A socket whose queue overflows is closed;
the client reconnects and resynchronises.

Pub/Sub may lose a message if a process is briefly disconnected from Redis;
that is accepted for chats (§8). Game events will add sequence numbers and
a Redis Stream on top (step 4).
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections import defaultdict
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from starlette.websockets import WebSocket, WebSocketState

logger = logging.getLogger(__name__)

REDIS_PREFIX = "ws:"
# Orders for every worker (e.g. close a banned user's sockets); also keeps the
# subscriber alive when no socket is open.
CONTROL_CHANNEL = f"{REDIS_PREFIX}_control"
SEND_QUEUE_SIZE = 256
SEND_TIMEOUT_S = 10.0
CLOSE_SLOW_CONSUMER = 4008


def user_channel(user_id: int) -> str:
    return f"user:{user_id}"


class Connection:
    """One open socket of one user, with its own outgoing queue."""

    def __init__(self, websocket: WebSocket, user_id: int) -> None:
        self.id = uuid.uuid4().hex
        self.websocket = websocket
        self.user_id = user_id
        self.channels: set[str] = set()
        self._queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=SEND_QUEUE_SIZE)
        self._writer: asyncio.Task[None] | None = None
        self._close_code = 1000
        self.closed = asyncio.Event()

    def start(self) -> None:
        self._writer = asyncio.create_task(self._write_loop(), name=f"ws-writer-{self.id}")

    def send(self, payload: str) -> bool:
        """Queue a message; False (and the socket is closed) if the client is too slow."""
        if self.closed.is_set():
            return False
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            logger.warning("slow websocket consumer closed", extra={"user_id": self.user_id})
            self.close(CLOSE_SLOW_CONSUMER)
            return False
        return True

    def close(self, code: int = 1000) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        self._close_code = code
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    async def wait_closed(self) -> None:
        if self._writer:
            with contextlib.suppress(asyncio.CancelledError):
                await self._writer

    async def _write_loop(self) -> None:
        try:
            while (payload := await self._queue.get()) is not None:
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    await self.websocket.send_text(payload)
        except Exception:  # client gone or too slow: the reader loop will notice
            logger.debug("websocket writer stopped", exc_info=True)
        finally:
            self.closed.set()
            if self.websocket.application_state is WebSocketState.CONNECTED:
                with contextlib.suppress(Exception):
                    await self.websocket.close(self._close_code)


class ConnectionManager:
    def __init__(self, redis: "Redis") -> None:
        self._redis = redis
        self._pubsub: PubSub | None = None
        self._listener: asyncio.Task[None] | None = None
        self._channels: dict[str, set[Connection]] = defaultdict(set)
        self._lock = asyncio.Lock()  # guards Redis (un)subscribe vs local sets

    # --- Lifecycle ---------------------------------------------------------------

    async def start(self) -> None:
        self._pubsub = self._redis.pubsub(ignore_subscribe_messages=True)
        await self._pubsub.subscribe(CONTROL_CHANNEL)
        self._listener = asyncio.create_task(self._listen(), name="ws-pubsub-listener")

    async def stop(self) -> None:
        for conns in list(self._channels.values()):
            for conn in list(conns):
                conn.close(1001)  # going away: the client reconnects to another worker
        if self._listener:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
        if self._pubsub:
            await self._pubsub.aclose()

    # --- Connections and channels -----------------------------------------------------

    async def connect(self, websocket: WebSocket, user_id: int) -> Connection:
        conn = Connection(websocket, user_id)
        conn.start()
        await self.subscribe(conn, user_channel(user_id))
        return conn

    async def disconnect(self, conn: Connection) -> None:
        conn.close()
        for channel in list(conn.channels):
            await self.unsubscribe(conn, channel)
        await conn.wait_closed()

    async def subscribe(self, conn: Connection, channel: str) -> None:
        async with self._lock:
            local = self._channels[channel]
            if not local and self._pubsub is not None:
                await self._pubsub.subscribe(REDIS_PREFIX + channel)
            local.add(conn)
            conn.channels.add(channel)

    async def unsubscribe(self, conn: Connection, channel: str) -> None:
        async with self._lock:
            local = self._channels.get(channel)
            conn.channels.discard(channel)
            if local is None:
                return
            local.discard(conn)
            if not local:
                del self._channels[channel]
                if self._pubsub is not None:
                    await self._pubsub.unsubscribe(REDIS_PREFIX + channel)

    def local_count(self, channel: str) -> int:
        return len(self._channels.get(channel, ()))

    # --- Messages -----------------------------------------------------------------

    async def publish(self, channel: str, data: dict[str, Any]) -> None:
        """Send to every subscriber of ``channel``, on every worker."""
        message = json.dumps({"type": "event", "channel": channel, "data": data})
        await self._redis.publish(REDIS_PREFIX + channel, message)

    async def send_to_user(self, user_id: int, data: dict[str, Any]) -> None:
        await self.publish(user_channel(user_id), data)

    async def kick_user(self, user_id: int, code: int) -> None:
        """Close every socket of ``user_id``, on every worker (ban)."""
        order = {"op": "kick", "user_id": user_id, "code": code}
        await self._redis.publish(CONTROL_CHANNEL, json.dumps(order))

    def _control(self, payload: str) -> None:
        try:
            order = json.loads(payload)
            if order.get("op") == "kick":
                for conn in list(self._channels.get(user_channel(int(order["user_id"])), ())):
                    conn.close(int(order["code"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            logger.warning("invalid control message ignored")

    def _deliver(self, redis_channel: str, payload: str) -> None:
        if redis_channel == CONTROL_CHANNEL:
            self._control(payload)
            return
        channel = redis_channel.removeprefix(REDIS_PREFIX)
        for conn in list(self._channels.get(channel, ())):
            conn.send(payload)

    async def _listen(self) -> None:
        pubsub = self._pubsub
        if pubsub is None:  # pragma: no cover - start() sets it first
            raise RuntimeError("ConnectionManager.start() was not called")
        while True:
            try:
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        self._deliver(message["channel"], message["data"])
            except asyncio.CancelledError:
                raise
            except Exception:
                # Redis restarted or the connection dropped: redis-py reconnects and
                # resubscribes on the next read. Messages in between are lost (§8).
                logger.exception("pubsub listener error, retrying")
                await asyncio.sleep(1)

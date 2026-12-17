"""WebSocket tickets, connection manager and cross-worker fan-out (cahier des charges §8)."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import uvicorn
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.websockets import WebSocketState
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from app.main import app
from app.models import User
from app.realtime.manager import CLOSE_SLOW_CONSUMER, SEND_QUEUE_SIZE, ConnectionManager
from tests.fakes import FakeSms
from tests.test_auth import register

# --- Live server ---------------------------------------------------------------------


@pytest.fixture
async def live(api: AsyncClient, redis: Redis) -> AsyncIterator[str]:
    """A real Uvicorn server on a free port, sharing the test DB and Redis of ``api``."""
    manager = ConnectionManager(redis)
    await manager.start()
    app.state.ws_manager = manager
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"ws://127.0.0.1:{port}"
    finally:
        await manager.stop()
        server.should_exit = True
        await task


async def login_ticket(api: AsyncClient, sms: FakeSms, username: str, phone: str) -> str:
    tokens = await register(api, sms, username=username, phone=phone)
    resp = await api.post(
        "/api/ws/ticket", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert resp.status_code == 200
    assert resp.json()["expires_in"] == 30
    return str(resp.json()["ticket"])


async def recv(ws: ClientConnection) -> dict[str, Any]:
    async with asyncio.timeout(3):
        result: dict[str, Any] = json.loads(await ws.recv())
        return result


async def close_code(url: str) -> int | None:
    async with connect(url) as ws:
        with pytest.raises(ConnectionClosed) as info:
            async with asyncio.timeout(3):
                await ws.recv()
    return info.value.rcvd.code if info.value.rcvd else None


# --- Tickets -------------------------------------------------------------------------


async def test_ticket_route_requires_authentication(api: AsyncClient) -> None:
    assert (await api.post("/api/ws/ticket")).status_code == 401


async def test_connection_without_valid_ticket_is_refused(live: str) -> None:
    assert await close_code(f"{live}/ws/connect") == 4401
    assert await close_code(f"{live}/ws/connect?ticket=forged") == 4401


async def test_ticket_works_once(live: str, api: AsyncClient, sms: FakeSms) -> None:
    ticket = await login_ticket(api, sms, "Rakoto", "0341234567")
    async with connect(f"{live}/ws/connect?ticket={ticket}") as ws:
        hello = await recv(ws)
        assert hello["type"] == "hello"
        assert await close_code(f"{live}/ws/connect?ticket={ticket}") == 4401


async def test_ticket_expires(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    redis: Redis,
) -> None:
    ticket = await login_ticket(api, sms, "Rakoto", "0341234567")
    await redis.pexpire(f"ws:ticket:{ticket}", 1)
    await asyncio.sleep(0.05)
    assert await close_code(f"{live}/ws/connect?ticket={ticket}") == 4401


async def test_banned_user_is_refused(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
) -> None:
    ticket = await login_ticket(api, sms, "Rakoto", "0341234567")
    async with engine.begin() as conn:
        await conn.execute(update(User).values(is_banned=True))
    assert await close_code(f"{live}/ws/connect?ticket={ticket}") == 4403


# --- Protocol --------------------------------------------------------------------------


async def test_ping_subscribe_and_receive(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
) -> None:
    ticket = await login_ticket(api, sms, "Rakoto", "0341234567")
    async with connect(f"{live}/ws/connect?ticket={ticket}") as ws:
        await recv(ws)  # hello
        await ws.send(json.dumps({"type": "ping"}))
        assert await recv(ws) == {"type": "pong"}

        await ws.send(json.dumps({"type": "subscribe", "channel": "chat:game:ludo"}))
        assert await recv(ws) == {"type": "subscribed", "channel": "chat:game:ludo"}
        await app.state.ws_manager.publish("chat:game:ludo", {"text": "salama"})
        assert await recv(ws) == {
            "type": "event",
            "channel": "chat:game:ludo",
            "data": {"text": "salama"},
        }


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("not json", "invalid_message"),
        (json.dumps({"no": "type"}), "invalid_message"),
        (json.dumps({"type": "dance"}), "unknown_type"),
        (json.dumps({"type": "subscribe", "channel": "user:1"}), "forbidden_channel"),
        (json.dumps({"type": "subscribe", "channel": "chat:game:blackjack"}), "forbidden_channel"),
        (json.dumps({"type": "ping", "pad": "x" * 5000}), "message_too_large"),
    ],
)
async def test_bad_messages_get_an_error_not_a_crash(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    message: str,
    code: str,
) -> None:
    ticket = await login_ticket(api, sms, "Rakoto", "0341234567")
    async with connect(f"{live}/ws/connect?ticket={ticket}") as ws:
        await recv(ws)
        await ws.send(message)
        assert (await recv(ws))["code"] == code
        await ws.send(json.dumps({"type": "ping"}))  # still alive
        assert await recv(ws) == {"type": "pong"}


async def test_private_events_reach_every_device_of_the_user(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
) -> None:
    tokens = await register(api, sms, username="Rakoto", phone="0341234567")
    auth = {"Authorization": f"Bearer {tokens['access_token']}"}
    tickets = [(await api.post("/api/ws/ticket", headers=auth)).json()["ticket"] for _ in range(2)]
    async with (
        connect(f"{live}/ws/connect?ticket={tickets[0]}") as phone,
        connect(f"{live}/ws/connect?ticket={tickets[1]}") as tablet,
    ):
        user_id = (await recv(phone))["user_id"]
        await recv(tablet)
        await app.state.ws_manager.send_to_user(user_id, {"balance": 4_000})
        for ws in (phone, tablet):
            assert (await recv(ws))["data"] == {"balance": 4_000}


# --- Manager: several workers, slow clients -------------------------------------------------


class FakeSocket:
    """Stands in for a Starlette WebSocket in manager-level tests."""

    def __init__(self, block: bool = False) -> None:
        self.received: list[dict[str, Any]] = []
        self.block = block
        self.application_state = WebSocketState.CONNECTED
        self.close_code: int | None = None

    async def send_text(self, payload: str) -> None:
        if self.block:
            await asyncio.Event().wait()  # a phone that never reads
        self.received.append(json.loads(payload))

    async def close(self, code: int = 1000) -> None:
        self.close_code = code
        self.application_state = WebSocketState.DISCONNECTED


async def eventually(condition: Any, timeout: float = 3) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def test_two_workers_deliver_the_same_messages(redis: Redis) -> None:
    """Exit criterion of step 3: what one worker publishes, every worker delivers."""
    worker_a, worker_b = ConnectionManager(redis), ConnectionManager(redis)
    await worker_a.start()
    await worker_b.start()
    try:
        on_a, on_b = FakeSocket(), FakeSocket()
        conn_a = await worker_a.connect(on_a, user_id=1)  # type: ignore[arg-type]
        conn_b = await worker_b.connect(on_b, user_id=2)  # type: ignore[arg-type]
        await worker_a.subscribe(conn_a, "chat:global")
        await worker_b.subscribe(conn_b, "chat:global")

        for i in range(20):
            await (worker_a if i % 2 else worker_b).publish("chat:global", {"n": i})

        await eventually(lambda: len(on_a.received) == len(on_b.received) == 20)
        assert [m["data"]["n"] for m in on_a.received] == list(range(20))
        assert on_a.received == on_b.received  # same messages, same order, no duplicate

        # After unsubscribing, worker B stops receiving the channel.
        await worker_b.unsubscribe(conn_b, "chat:global")
        assert worker_b.local_count("chat:global") == 0
        await worker_a.publish("chat:global", {"n": 99})
        await eventually(lambda: len(on_a.received) == 21)
        await asyncio.sleep(0.1)
        assert len(on_b.received) == 20
    finally:
        await worker_a.stop()
        await worker_b.stop()


async def test_slow_consumer_is_closed_without_blocking_others(redis: Redis) -> None:
    manager = ConnectionManager(redis)
    await manager.start()
    try:
        slow, fast = FakeSocket(block=True), FakeSocket()
        slow_conn = await manager.connect(slow, user_id=1)  # type: ignore[arg-type]
        fast_conn = await manager.connect(fast, user_id=2)  # type: ignore[arg-type]
        await manager.subscribe(slow_conn, "chat:global")
        await manager.subscribe(fast_conn, "chat:global")

        for i in range(SEND_QUEUE_SIZE + 10):
            await manager.publish("chat:global", {"n": i})

        await eventually(lambda: len(fast.received) == SEND_QUEUE_SIZE + 10)
        assert slow_conn.closed.is_set()
        assert slow_conn._close_code == CLOSE_SLOW_CONSUMER
    finally:
        await manager.stop()

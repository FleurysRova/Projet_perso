"""Chat moderation: reports by players, deletion, mute and ban by moderators (§10)."""

import asyncio
import json

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from app.chat.moderation import CLOSE_BANNED
from app.models import ChatMessage, ChatReport, ReportStatus, Sanction, SanctionType, User, UserRole
from app.realtime.manager import ConnectionManager
from tests.fakes import FakeSms
from tests.test_chat import answer, chatter, open_chat, say
from tests.test_ws import FakeSocket, eventually
from tests.wsutil import recv

Headers = dict[str, str]


async def account(
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    username: str,
    phone: str,
    role: UserRole = UserRole.PLAYER,
) -> tuple[int, Headers, str]:
    """(user id, auth headers, ws ticket) of a KYC N1 account with the given role."""
    token, ticket = await chatter(api, sms, engine, username, phone)
    async with engine.begin() as conn:
        user_id = await conn.scalar(
            update(User).where(User.username == username).values(role=role).returning(User.id)
        )
    assert user_id is not None
    return user_id, {"Authorization": f"Bearer {token}"}, ticket


async def message(engine: AsyncEngine, user_id: int, content: str, channel: str = "global") -> int:
    async with engine.begin() as conn:
        message_id = await conn.scalar(
            insert(ChatMessage)
            .values(channel=channel, user_id=user_id, content=content)
            .returning(ChatMessage.id)
        )
    assert message_id is not None
    return message_id


async def close_code_of(ws: ClientConnection) -> int | None:
    """Read until the server closes the socket; its close code."""
    try:
        async with asyncio.timeout(3):
            while True:
                await ws.recv()
    except ConnectionClosed as exc:
        return exc.rcvd.code if exc.rcvd else None


@pytest.fixture
async def cast(
    api: AsyncClient, sms: FakeSms, engine: AsyncEngine
) -> dict[str, tuple[int, Headers, str]]:
    return {
        "troll": await account(api, sms, engine, "Troll", "0341111111"),
        "victim": await account(api, sms, engine, "Rabe", "0342222222"),
        "mod": await account(api, sms, engine, "Modo", "0343333333", UserRole.SUPPORT),
    }


# --- Reports ---------------------------------------------------------------------------------


async def test_player_reports_a_message_once(
    api: AsyncClient, engine: AsyncEngine, cast: dict[str, tuple[int, Headers, str]]
) -> None:
    troll_id, troll, _ = cast["troll"]
    _, victim, _ = cast["victim"]
    _, mod, _ = cast["mod"]
    msg = await message(engine, troll_id, "insulte")
    url = f"/api/chat/messages/{msg}/report"

    first = await api.post(url, json={"reason": "insulte"}, headers=victim)
    assert first.status_code == 201
    again = await api.post(url, json={"reason": "encore"}, headers=victim)
    assert again.json() == first.json()  # no second report

    assert (await api.post(url, json={"reason": "moi"}, headers=troll)).status_code == 400
    missing = await api.post(
        "/api/chat/messages/999999/report", json={"reason": "x"}, headers=victim
    )
    assert missing.status_code == 404

    reports = (await api.get("/api/moderation/reports", headers=mod)).json()
    assert len(reports) == 1
    assert reports[0]["reporter"] == "Rabe"
    assert reports[0]["message"]["username"] == "Troll"
    assert reports[0]["message"]["content"] == "insulte"
    assert reports[0]["message"]["channel"] == "chat:global"


async def test_reports_are_rate_limited(
    api: AsyncClient, engine: AsyncEngine, redis: Redis, cast: dict[str, tuple[int, Headers, str]]
) -> None:
    troll_id, _, _ = cast["troll"]
    victim_id, victim, _ = cast["victim"]
    await redis.set(f"ratelimit:chat-report:{victim_id}", 20, ex=3600)
    msg = await message(engine, troll_id, "insulte")
    resp = await api.post(f"/api/chat/messages/{msg}/report", json={"reason": "x"}, headers=victim)
    assert resp.status_code == 429


async def test_players_cannot_moderate(
    api: AsyncClient, engine: AsyncEngine, cast: dict[str, tuple[int, Headers, str]]
) -> None:
    troll_id, _, _ = cast["troll"]
    _, victim, _ = cast["victim"]
    msg = await message(engine, troll_id, "insulte")
    calls = [
        api.get("/api/moderation/reports", headers=victim),
        api.delete(f"/api/moderation/messages/{msg}", headers=victim),
        api.post(
            f"/api/moderation/users/{troll_id}/mute",
            json={"minutes": 5, "reason": "x"},
            headers=victim,
        ),
        api.post(f"/api/moderation/users/{troll_id}/ban", json={"reason": "x"}, headers=victim),
    ]
    for call in calls:
        resp = await call
        assert (resp.status_code, resp.json()["detail"]) == (403, "staff_only")


async def test_staff_cannot_be_sanctioned_here(
    api: AsyncClient, cast: dict[str, tuple[int, Headers, str]]
) -> None:
    mod_id, mod, _ = cast["mod"]
    resp = await api.post(f"/api/moderation/users/{mod_id}/ban", json={"reason": "x"}, headers=mod)
    assert (resp.status_code, resp.json()["detail"]) == (403, "cannot_sanction_staff")


async def test_dismissed_report_leaves_the_queue(
    api: AsyncClient, engine: AsyncEngine, cast: dict[str, tuple[int, Headers, str]]
) -> None:
    troll_id, _, _ = cast["troll"]
    _, victim, _ = cast["victim"]
    _, mod, _ = cast["mod"]
    msg = await message(engine, troll_id, "pas si grave")
    report = await api.post(
        f"/api/chat/messages/{msg}/report", json={"reason": "x"}, headers=victim
    )
    report_id = report.json()["report_id"]

    assert (
        await api.post(f"/api/moderation/reports/{report_id}/dismiss", headers=mod)
    ).status_code == 204
    assert (await api.get("/api/moderation/reports", headers=mod)).json() == []
    dismissed = await api.get(
        "/api/moderation/reports", params={"status": "DISMISSED"}, headers=mod
    )
    assert [r["id"] for r in dismissed.json()] == [report_id]
    # Already handled: a second dismissal is refused.
    assert (
        await api.post(f"/api/moderation/reports/{report_id}/dismiss", headers=mod)
    ).status_code == 404


# --- Deleting a message ------------------------------------------------------------------------


async def test_deleted_message_disappears_everywhere(
    live: str,
    api: AsyncClient,
    engine: AsyncEngine,
    session: AsyncSession,
    redis: Redis,
    cast: dict[str, tuple[int, Headers, str]],
) -> None:
    _, _, troll_ticket = cast["troll"]
    _, victim, victim_ticket = cast["victim"]
    _, mod, _ = cast["mod"]
    troll_ws = await open_chat(live, troll_ticket, "chat:global")
    victim_ws = await open_chat(live, victim_ticket, "chat:global")
    try:
        await say(troll_ws, "chat:global", "message injurieux")
        msg = (await answer(troll_ws))["id"]
        assert (await recv(victim_ws))["data"]["id"] == msg
        params = {"channel": "chat:global"}
        before = (await api.get("/api/chat/history", params=params, headers=victim)).json()
        assert [m["id"] for m in before] == [msg]  # now cached in Redis
        await api.post(f"/api/chat/messages/{msg}/report", json={"reason": "x"}, headers=victim)

        assert (await api.delete(f"/api/moderation/messages/{msg}", headers=mod)).status_code == 204

        event = await recv(victim_ws)
        assert event["data"] == {"kind": "chat_deleted", "id": msg}
        after = await api.get("/api/chat/history", params=params, headers=victim)
        assert after.json() == []
    finally:
        await troll_ws.close()
        await victim_ws.close()

    stored = await session.get(ChatMessage, msg)
    assert stored is not None
    assert stored.is_deleted  # kept as evidence
    report = (await session.execute(select(ChatReport))).scalar_one()
    assert report.status is ReportStatus.ACTIONED


# --- Mute and ban ---------------------------------------------------------------------------------


async def test_mute_then_unmute(
    live: str,
    api: AsyncClient,
    session: AsyncSession,
    redis: Redis,
    cast: dict[str, tuple[int, Headers, str]],
) -> None:
    troll_id, _, troll_ticket = cast["troll"]
    mod_id, mod, _ = cast["mod"]
    ws = await open_chat(live, troll_ticket, "chat:global")
    try:
        resp = await api.post(
            f"/api/moderation/users/{troll_id}/mute",
            json={"minutes": 60, "reason": "insultes répétées"},
            headers=mod,
        )
        assert resp.status_code == 200
        notice = await recv(ws)  # told on every device
        assert notice["data"] == {"kind": "muted", "until": resp.json()["muted_until"]}

        await say(ws, "chat:global", "encore")
        assert (await answer(ws))["code"] == "muted"

        assert (
            await api.post(f"/api/moderation/users/{troll_id}/unmute", headers=mod)
        ).status_code == 204
        assert (await recv(ws))["data"] == {"kind": "unmuted"}
        await redis.delete(f"chat:rate:{troll_id}")
        await say(ws, "chat:global", "pardon")
        assert (await answer(ws))["type"] == "chat_ack"
    finally:
        await ws.close()

    sanction = (await session.execute(select(Sanction))).scalar_one()
    assert (sanction.type, sanction.admin_id, sanction.lifted_by) == (
        SanctionType.MUTE,
        mod_id,
        mod_id,
    )
    assert sanction.reason == "insultes répétées"


@pytest.mark.parametrize("minutes", [0, -5, 60 * 24 * 31])
async def test_mute_duration_is_bounded(
    api: AsyncClient, cast: dict[str, tuple[int, Headers, str]], minutes: int
) -> None:
    troll_id, _, _ = cast["troll"]
    _, mod, _ = cast["mod"]
    resp = await api.post(
        f"/api/moderation/users/{troll_id}/mute",
        json={"minutes": minutes, "reason": "x"},
        headers=mod,
    )
    assert resp.status_code == 422


async def test_ban_closes_sockets_and_sessions(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    session: AsyncSession,
    cast: dict[str, tuple[int, Headers, str]],
) -> None:
    troll_id, troll, troll_ticket = cast["troll"]
    _, mod, _ = cast["mod"]
    ws = await open_chat(live, troll_ticket, "chat:global")
    try:
        resp = await api.post(
            f"/api/moderation/users/{troll_id}/ban", json={"reason": "arnaque"}, headers=mod
        )
        assert resp.status_code == 204
        assert await close_code_of(ws) == CLOSE_BANNED
    finally:
        await ws.close()

    # The access token still in the client's hands no longer works.
    assert (await api.get("/api/me", headers=troll)).status_code == 403
    assert (await api.post("/api/ws/ticket", headers=troll)).status_code == 403
    login = await api.post(
        "/api/auth/login", json={"identifier": "Troll", "password": "mot-de-passe-solide"}
    )
    assert login.status_code == 403

    # Lifted: the player can log in again.
    assert (
        await api.post(f"/api/moderation/users/{troll_id}/unban", headers=mod)
    ).status_code == 204
    login = await api.post(
        "/api/auth/login", json={"identifier": "Troll", "password": "mot-de-passe-solide"}
    )
    assert login.status_code == 200
    sanction = (await session.execute(select(Sanction))).scalar_one()
    assert sanction.type is SanctionType.BAN
    assert sanction.lifted_at is not None


async def test_ban_reaches_sockets_on_every_worker(redis: Redis) -> None:
    worker_a, worker_b = ConnectionManager(redis), ConnectionManager(redis)
    await worker_a.start()
    await worker_b.start()
    try:
        on_b, other = FakeSocket(), FakeSocket()
        conn_b = await worker_b.connect(on_b, user_id=7)  # type: ignore[arg-type]
        conn_other = await worker_b.connect(other, user_id=8)  # type: ignore[arg-type]
        await worker_a.kick_user(7, CLOSE_BANNED)  # ordered from another worker
        await eventually(lambda: on_b.close_code == CLOSE_BANNED)
        assert conn_b.closed.is_set()
        assert not conn_other.closed.is_set()
        await redis.publish("ws:_control", json.dumps({"op": "kick"}))  # malformed: ignored
        await redis.publish("ws:_control", "not json")
        await asyncio.sleep(0.1)
        assert not conn_other.closed.is_set()
    finally:
        await worker_a.stop()
        await worker_b.stop()

"""Chat Global and game chats (cahier des charges §8 and §10, "Chats")."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from websockets.asyncio.client import ClientConnection, connect

from app.chat.filters import (
    MAX_LENGTH,
    PHONE_MASK,
    ChatRejectedError,
    ContentPolicy,
    clean,
)
from app.models import ChatMessage, KycLevel, User
from tests.fakes import FakeSms
from tests.test_auth import register
from tests.wsutil import new_ticket, recv

POLICY = ContentPolicy.build(allowed_domains=["pvp-ariary.mg"], extra_banned_words=["adala"])

# --- Content rules (pure) ---------------------------------------------------------------


def test_message_is_trimmed_and_kept() -> None:
    assert clean("  Salama   tompoko !  ", POLICY) == "Salama tompoko !"


@pytest.mark.parametrize("text", ["", "   ", "\u200b\u200b", "\n\n"])
def test_empty_message_refused(text: str) -> None:
    with pytest.raises(ChatRejectedError, match="empty_message"):
        clean(text, POLICY)


def test_length_limit_is_300_characters() -> None:
    assert clean("a" * MAX_LENGTH, POLICY) == "a" * MAX_LENGTH
    with pytest.raises(ChatRejectedError, match="message_too_long"):
        clean("a" * (MAX_LENGTH + 1), POLICY)


@pytest.mark.parametrize(
    "text",
    [
        "va sur http://arnaque.example",
        "https://t.me/groupe",
        "www.gains-faciles.net",
        "rejoins bit.ly/abc",
        "mon site: argent-rapide.mg",
        "WhatsApp.com/invite",
        "tg://join?invite=x",
    ],
)
def test_links_refused(text: str) -> None:
    with pytest.raises(ChatRejectedError, match="link_not_allowed"):
        clean(text, POLICY)


@pytest.mark.parametrize(
    "text",
    ["https://pvp-ariary.mg/regles", "aide.pvp-ariary.mg", "www.pvp-ariary.mg/faq"],
)
def test_allowed_domains_pass(text: str) -> None:
    assert clean(text, POLICY) == text


def test_lookalike_of_allowed_domain_refused() -> None:
    with pytest.raises(ChatRejectedError):
        clean("https://pvp-ariary.mg.arnaque.com", POLICY)
    with pytest.raises(ChatRejectedError):
        clean("https://fakepvp-ariary.mg", POLICY)


@pytest.mark.parametrize(
    "number",
    ["0341234567", "034 12 345 67", "+261 34 12 345 67", "034.12.345.67", "261-34-123-4567"],
)
def test_phone_numbers_masked(number: str) -> None:
    assert clean(f"appelle {number} vite", POLICY) == f"appelle {PHONE_MASK} vite"


def test_scores_and_amounts_not_masked() -> None:
    text = "gagné 2-1, mise 5000 Ar, table 12"
    assert clean(text, POLICY) == text


@pytest.mark.parametrize("word", ["connard", "CONNARD", "C0nn4rd", "connnnard", "Adala"])
def test_banned_words_censored(word: str) -> None:
    assert clean(f"espèce de {word} !", POLICY) == f"espèce de {'*' * len(word)} !"


def test_banned_word_inside_other_word_is_kept() -> None:
    # "computer" contains "pute": only whole words are censored.
    assert clean("mon computer rame", POLICY) == "mon computer rame"


def test_invisible_characters_cannot_hide_a_word() -> None:
    assert clean("con\u200bnard", POLICY) == "*******"


# --- Posting through the WebSocket ------------------------------------------------------


async def chatter(
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    username: str,
    phone: str,
    kyc: KycLevel = KycLevel.N1,
) -> tuple[str, str]:
    """A registered user at the given KYC level: (access token, ws ticket)."""
    tokens = await register(api, sms, username=username, phone=phone)
    async with engine.begin() as conn:
        await conn.execute(update(User).where(User.username == username).values(kyc_level=kyc))
    token = str(tokens["access_token"])
    return token, await new_ticket(api, token)


async def open_chat(live: str, ticket: str, channel: str) -> ClientConnection:
    ws = await connect(f"{live}/ws/connect?ticket={ticket}")
    assert (await recv(ws))["type"] == "hello"
    await ws.send(json.dumps({"type": "subscribe", "channel": channel}))
    assert (await recv(ws))["type"] == "subscribed"
    return ws


async def say(ws: ClientConnection, channel: str, content: object) -> None:
    await ws.send(json.dumps({"type": "chat", "channel": channel, "content": content}))


async def answer(ws: ClientConnection) -> dict[str, Any]:
    """The server's reply to our last request, skipping chat broadcasts.

    The ack and the broadcast of our own message may arrive in either order:
    the broadcast goes through Redis Pub/Sub, the ack does not.
    """
    while (message := await recv(ws))["type"] == "event":
        pass
    return message


async def test_message_reaches_subscribers_and_is_stored(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    session: AsyncSession,
) -> None:
    _, ticket_a = await chatter(api, sms, engine, "Rakoto", "0341234567")
    _, ticket_b = await chatter(api, sms, engine, "Rabe", "0321234567", kyc=KycLevel.N0)
    alice = await open_chat(live, ticket_a, "chat:game:ludo")
    bob = await open_chat(live, ticket_b, "chat:game:ludo")
    try:
        await say(alice, "chat:game:ludo", "Salama, appelle 034 11 222 33")
        first, second = await recv(alice), await recv(alice)
        ack, own = (first, second) if first["type"] == "chat_ack" else (second, first)
        assert ack["type"] == "chat_ack"
        for event in (own, await recv(bob)):
            assert event["channel"] == "chat:game:ludo"
            assert event["data"]["id"] == ack["id"]
            assert event["data"]["username"] == "Rakoto"
            assert event["data"]["content"] == f"Salama, appelle {PHONE_MASK}"
    finally:
        await alice.close()
        await bob.close()

    stored = (await session.execute(select(ChatMessage))).scalar_one()
    assert stored.channel == "game:ludo"  # names of §9
    assert stored.content == f"Salama, appelle {PHONE_MASK}"


async def test_spammer_is_blocked(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    session: AsyncSession,
) -> None:
    """Exit criterion of step 3: 1 message per 1.5 s, the rest is refused."""
    _, ticket = await chatter(api, sms, engine, "Rakoto", "0341234567")
    ws = await open_chat(live, ticket, "chat:game:poker")
    try:
        accepted, refused = 0, 0
        for i in range(10):
            await say(ws, "chat:game:poker", f"spam {i}")
            reply = await answer(ws)
            if reply["type"] == "chat_ack":
                accepted += 1
            else:
                assert reply["code"] == "rate_limited"
                assert 0 < reply["retry_after_ms"] <= 1500
                refused += 1
        assert (accepted, refused) == (1, 9)

        await asyncio.sleep(1.6)  # the window has passed: allowed again
        await say(ws, "chat:game:poker", "re-salama")
        assert (await answer(ws))["type"] == "chat_ack"
    finally:
        await ws.close()
    count = len((await session.execute(select(ChatMessage.id))).all())
    assert count == 2


async def test_global_chat_needs_kyc_n1(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
) -> None:
    _, ticket = await chatter(api, sms, engine, "Rakoto", "0341234567", kyc=KycLevel.N0)
    ws = await open_chat(live, ticket, "chat:global")  # reading is open to everyone
    try:
        await say(ws, "chat:global", "Salama")
        assert (await recv(ws))["code"] == "kyc_required"
    finally:
        await ws.close()


async def test_muted_user_cannot_post_until_the_end_of_the_mute(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    redis: Redis,
) -> None:
    _, ticket = await chatter(api, sms, engine, "Rakoto", "0341234567")
    until = datetime.now(UTC) + timedelta(hours=1)
    async with engine.begin() as conn:
        await conn.execute(update(User).values(muted_until=until))
    ws = await open_chat(live, ticket, "chat:global")
    try:
        await say(ws, "chat:global", "Salama")
        reply = await recv(ws)
        assert reply["code"] == "muted"
        assert datetime.fromisoformat(reply["until"]) == until

        async with engine.begin() as conn:  # the mute is over
            await conn.execute(update(User).values(muted_until=datetime.now(UTC)))
        await redis.delete(*await redis.keys("chat:rate:*"))
        await say(ws, "chat:global", "Salama")
        assert (await answer(ws))["type"] == "chat_ack"
    finally:
        await ws.close()


@pytest.mark.parametrize(
    ("channel", "content", "code"),
    [
        ("chat:game:blackjack", "hello", "forbidden_channel"),
        ("user:1", "hello", "forbidden_channel"),
        (None, "hello", "forbidden_channel"),
        ("chat:global", 42, "invalid_message"),
        ("chat:global", "x" * 301, "message_too_long"),
        ("chat:global", "go sur arnaque.com", "link_not_allowed"),
    ],
)
async def test_invalid_messages_refused(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    channel: object,
    content: object,
    code: str,
) -> None:
    _, ticket = await chatter(api, sms, engine, "Rakoto", "0341234567")
    ws = await open_chat(live, ticket, "chat:global")
    try:
        await ws.send(json.dumps({"type": "chat", "channel": channel, "content": content}))
        assert (await recv(ws))["code"] == code
    finally:
        await ws.close()


# --- History -------------------------------------------------------------------------------


async def test_history_keeps_the_50_latest_and_survives_a_redis_restart(
    live: str,
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
    redis: Redis,
) -> None:
    token, ticket = await chatter(api, sms, engine, "Rakoto", "0341234567")
    auth = {"Authorization": f"Bearer {token}"}
    params = {"channel": "chat:game:echecs"}

    # Older messages already in the database (posted before the cache existed).
    async with engine.begin() as conn:
        user_id = (await conn.execute(select(User.id).where(User.username == "Rakoto"))).scalar()
        await conn.execute(
            insert(ChatMessage),
            [{"channel": "game:echecs", "user_id": user_id, "content": f"m{i}"} for i in range(55)],
        )
    first = (await api.get("/api/chat/history", params=params, headers=auth)).json()
    assert [m["content"] for m in first] == [f"m{i}" for i in range(5, 55)]  # oldest first
    assert await redis.llen("chat:history:chat:game:echecs") == 50

    ws = await open_chat(live, ticket, "chat:game:echecs")
    try:
        await say(ws, "chat:game:echecs", "nouveau")
        assert (await answer(ws))["type"] == "chat_ack"
    finally:
        await ws.close()
    second = (await api.get("/api/chat/history", params=params, headers=auth)).json()
    assert len(second) == 50
    assert second[-1]["content"] == "nouveau"
    assert second[0]["content"] == "m6"

    await redis.flushdb()  # Redis restarted: rebuilt from PostgreSQL
    third = (await api.get("/api/chat/history", params=params, headers=auth)).json()
    assert third == second


async def test_history_hides_deleted_messages_and_checks_the_channel(
    api: AsyncClient,
    sms: FakeSms,
    engine: AsyncEngine,
) -> None:
    tokens = await register(api, sms, username="Rakoto", phone="0341234567")
    auth = {"Authorization": f"Bearer {tokens['access_token']}"}
    async with engine.begin() as conn:
        user_id = (await conn.execute(select(User.id))).scalars().all()[-1]
        await conn.execute(
            insert(ChatMessage),
            [
                {
                    "channel": "global",
                    "user_id": user_id,
                    "content": "visible",
                    "is_deleted": False,
                },
                {"channel": "global", "user_id": user_id, "content": "caché", "is_deleted": True},
            ],
        )
    resp = await api.get("/api/chat/history", params={"channel": "chat:global"}, headers=auth)
    assert [m["content"] for m in resp.json()] == ["visible"]

    resp = await api.get("/api/chat/history", params={"channel": "user:1"}, headers=auth)
    assert resp.status_code == 404
    resp = await api.get("/api/chat/history", params={"channel": "chat:global"})
    assert resp.status_code == 401

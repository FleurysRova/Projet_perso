"""Helpers for tests that talk to the live WebSocket server (fixture ``live``)."""

import asyncio
import json
from typing import Any

import pytest
from httpx import AsyncClient
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from tests.fakes import FakeSms
from tests.test_auth import register


async def new_ticket(api: AsyncClient, access_token: str) -> str:
    resp = await api.post("/api/ws/ticket", headers={"Authorization": f"Bearer {access_token}"})
    assert resp.status_code == 200
    assert resp.json()["expires_in"] == 30
    return str(resp.json()["ticket"])


async def login_ticket(api: AsyncClient, sms: FakeSms, username: str, phone: str) -> str:
    tokens = await register(api, sms, username=username, phone=phone)
    return await new_ticket(api, str(tokens["access_token"]))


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

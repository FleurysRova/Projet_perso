from httpx import AsyncClient

from app.api.health import Probe, get_probes
from app.main import app


async def _ok() -> None:
    return None


async def _fail() -> None:
    raise ConnectionError("down")


def _override(probes: dict[str, Probe]) -> None:
    app.dependency_overrides[get_probes] = lambda: probes


async def test_live(client: AsyncClient) -> None:
    resp = await client.get("/api/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_ready_all_ok(client: AsyncClient) -> None:
    _override({"postgres": _ok, "redis": _ok})
    resp = await client.get("/api/health/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


async def test_ready_reports_failing_dependency(client: AsyncClient) -> None:
    _override({"postgres": _ok, "redis": _fail})
    resp = await client.get("/api/health/ready")
    assert resp.status_code == 503
    assert resp.json()["checks"] == {"postgres": "ok", "redis": "fail"}


async def test_request_id_is_echoed(client: AsyncClient) -> None:
    resp = await client.get("/api/health/live", headers={"X-Request-ID": "abc123"})
    assert resp.headers["X-Request-ID"] == "abc123"

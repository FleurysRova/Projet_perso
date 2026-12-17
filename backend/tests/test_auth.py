"""Registration with OTP, login, JWT and refresh tokens (cahier des charges §2, §8, §10)."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.auth import otp
from app.core.config import get_settings
from app.core.phone import InvalidPhoneError, normalize_phone
from app.core.security import create_access_token
from app.models import KycLevel, User, Wallet

PHONE = "034 12 345 67"
E164 = "+261341234567"
ADULT = (date.today() - timedelta(days=365 * 25)).isoformat()


class FakeSms:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, phone: str, message: str) -> None:
        self.sent.append((phone, message))

    def last_code(self) -> str:
        return self.sent[-1][1].split("code est ")[1][:6]


@pytest.fixture
def sms(monkeypatch: pytest.MonkeyPatch) -> FakeSms:
    fake = FakeSms()
    monkeypatch.setattr(otp, "sms_sender", lambda settings: fake)
    return fake


async def request_code(api: AsyncClient, phone: str = PHONE) -> int:
    return (await api.post("/api/auth/otp", json={"phone": phone})).status_code


async def register(
    api: AsyncClient, sms: FakeSms, username: str = "Rakoto", phone: str = PHONE, **extra: object
) -> dict[str, object]:
    assert await request_code(api, phone) == 202
    body = {
        "phone": phone,
        "code": sms.last_code(),
        "username": username,
        "password": "mot-de-passe-solide",
        "date_of_birth": ADULT,
        "accept_terms": True,
        **extra,
    }
    resp = await api.post("/api/auth/register", json=body)
    return {"status": resp.status_code, **resp.json()}


# --- Phone numbers -------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw", ["0341234567", "034 12 345 67", "+261 34 12 345 67", "261341234567", "00261341234567"]
)
def test_phone_formats_normalise_to_e164(raw: str) -> None:
    assert normalize_phone(raw) == E164


@pytest.mark.parametrize("raw", ["0201234567", "03412345", "+33612345678", "abc"])
def test_invalid_phone_rejected(raw: str) -> None:
    with pytest.raises(InvalidPhoneError):
        normalize_phone(raw)


# --- Registration -------------------------------------------------------------------


async def test_register_creates_n0_account_with_wallet(
    api: AsyncClient, sms: FakeSms, engine: AsyncEngine
) -> None:
    result = await register(api, sms)
    assert result["status"] == 201
    assert sms.sent[0][0] == E164

    me = await api.get("/api/me", headers={"Authorization": f"Bearer {result['access_token']}"})
    assert me.status_code == 200
    assert me.json()["username"] == "Rakoto"
    assert me.json()["kyc_level"] == "N0"

    async with async_sessionmaker(engine)() as s:
        user = await s.scalar(select(User).where(User.phone == E164))
        assert user is not None
        assert user.kyc_level is KycLevel.N0
        assert user.phone_verified
        assert user.terms_accepted_at is not None
        assert user.password_hash is not None
        assert user.password_hash.startswith("$argon2id$")
        assert await s.get(Wallet, user.id) is not None


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"date_of_birth": (date.today() - timedelta(days=365 * 17)).isoformat()}, "underage"),
        ({"accept_terms": False}, "terms_not_accepted"),
        ({"username": "a b"}, "invalid_username"),
        ({"password": "court"}, "invalid_password"),
    ],
)
async def test_register_validation(
    api: AsyncClient, sms: FakeSms, override: dict[str, object], code: str
) -> None:
    result = await register(api, sms, **override)
    assert (result["status"], result["detail"]) == (422, code)


async def test_wrong_code_refused_and_code_dies_after_5_attempts(
    api: AsyncClient, sms: FakeSms
) -> None:
    await request_code(api)
    good = sms.last_code()
    wrong = "000000" if good != "000000" else "111111"
    body = {
        "phone": PHONE,
        "username": "Rakoto",
        "password": "mot-de-passe-solide",
        "date_of_birth": ADULT,
        "accept_terms": True,
    }
    for _ in range(5):
        resp = await api.post("/api/auth/register", json={**body, "code": wrong})
        assert resp.json()["detail"] == "invalid_code"
    # Even the right code no longer works: brute force over 10^6 codes is impossible.
    resp = await api.post("/api/auth/register", json={**body, "code": good})
    assert resp.json()["detail"] == "invalid_code"


async def test_phone_and_username_are_unique(api: AsyncClient, sms: FakeSms) -> None:
    assert (await register(api, sms))["status"] == 201
    # Same username, other case, other phone.
    result = await register(api, sms, username="RAKOTO", phone="0331234567")
    assert (result["status"], result["detail"]) == (409, "username_taken")


async def test_otp_request_does_not_reveal_existing_accounts(
    api: AsyncClient, sms: FakeSms, redis: Redis
) -> None:
    await register(api, sms)
    sent_before = len(sms.sent)
    await redis.flushdb()  # clear the per-phone cooldown
    assert await request_code(api) == 202  # same answer as for a new number...
    assert len(sms.sent) == sent_before  # ...but nothing is sent


async def test_otp_sending_is_rate_limited(api: AsyncClient, sms: FakeSms) -> None:
    assert await request_code(api) == 202
    resp = await api.post("/api/auth/otp", json={"phone": PHONE})
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0
    assert len(sms.sent) == 1


async def test_code_is_single_use_under_concurrency(redis: Redis) -> None:
    settings = get_settings()
    sms = FakeSms()
    await otp.request_code(redis, settings, sms, E164, otp.OtpPurpose.REGISTER, "1.2.3.4")
    code = sms.last_code()
    results = await asyncio.gather(
        *(otp.verify_code(redis, settings, E164, otp.OtpPurpose.REGISTER, code) for _ in range(10))
    )
    assert sum(results) == 1


async def test_code_never_stored_in_clear(redis: Redis) -> None:
    sms = FakeSms()
    await otp.request_code(redis, get_settings(), sms, E164, otp.OtpPurpose.REGISTER, "1.2.3.4")
    stored = await redis.hgetall(f"otp:register:{E164}")
    assert sms.last_code() not in str(stored)


# --- Login ----------------------------------------------------------------------------


async def test_login_by_phone_or_username(api: AsyncClient, sms: FakeSms) -> None:
    await register(api, sms)
    for identifier in ("0341234567", "rakoto", "RAKOTO"):
        resp = await api.post(
            "/api/auth/login", json={"identifier": identifier, "password": "mot-de-passe-solide"}
        )
        assert resp.status_code == 200, identifier
        assert resp.json()["token_type"] == "bearer"


async def test_login_errors_are_identical_for_unknown_user_and_wrong_password(
    api: AsyncClient, sms: FakeSms
) -> None:
    await register(api, sms)
    unknown = await api.post("/api/auth/login", json={"identifier": "nobody", "password": "x" * 8})
    wrong = await api.post("/api/auth/login", json={"identifier": "rakoto", "password": "x" * 8})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json() == {"detail": "invalid_credentials"}


async def test_login_limited_to_5_attempts_per_15_minutes(api: AsyncClient, sms: FakeSms) -> None:
    await register(api, sms)
    for _ in range(5):
        resp = await api.post("/api/auth/login", json={"identifier": "rakoto", "password": "x" * 8})
        assert resp.status_code == 401
    # The 6th attempt is refused even with the right password.
    resp = await api.post(
        "/api/auth/login", json={"identifier": "rakoto", "password": "mot-de-passe-solide"}
    )
    assert resp.status_code == 429
    assert 0 < int(resp.headers["Retry-After"]) <= 15 * 60


async def test_banned_user_cannot_log_in_or_use_tokens(
    api: AsyncClient, sms: FakeSms, engine: AsyncEngine
) -> None:
    tokens = await register(api, sms)
    async with async_sessionmaker(engine)() as s, s.begin():
        user = await s.scalar(select(User).where(User.phone == E164))
        assert user is not None
        user.is_banned = True
    resp = await api.post(
        "/api/auth/login", json={"identifier": "rakoto", "password": "mot-de-passe-solide"}
    )
    assert (resp.status_code, resp.json()["detail"]) == (403, "account_banned")
    me = await api.get("/api/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 403
    refresh = await api.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refresh.status_code == 401


# --- Tokens -----------------------------------------------------------------------------


async def test_access_token_lasts_15_minutes(api: AsyncClient, sms: FakeSms) -> None:
    tokens = await register(api, sms)
    claims = jwt.decode(str(tokens["access_token"]), options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert tokens["expires_in"] == 15 * 60


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        # Signed with another secret.
        jwt.encode({"sub": "1", "typ": "access"}, "x" * 40, algorithm="HS256"),
        # "alg: none": the classic JWT forgery.
        jwt.encode({"sub": "1", "typ": "access"}, None, algorithm="none"),
    ],
)
async def test_forged_tokens_rejected(api: AsyncClient, token: str) -> None:
    resp = await api.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_expired_access_token_rejected(api: AsyncClient, sms: FakeSms) -> None:
    await register(api, sms)
    settings = get_settings().model_copy(update={"access_token_ttl_s": -1})
    token = create_access_token(settings, 1, "player")
    resp = await api.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_refresh_rotates_the_token(api: AsyncClient, sms: FakeSms) -> None:
    first = await register(api, sms)
    resp = await api.post("/api/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert resp.status_code == 200
    second = resp.json()
    assert second["refresh_token"] != first["refresh_token"]
    me = await api.get("/api/me", headers={"Authorization": f"Bearer {second['access_token']}"})
    assert me.status_code == 200


async def test_replayed_refresh_token_revokes_every_session(api: AsyncClient, sms: FakeSms) -> None:
    stolen = (await register(api, sms))["refresh_token"]
    legit = (await api.post("/api/auth/refresh", json={"refresh_token": stolen})).json()
    # The thief replays the old token: refused, and the legitimate session dies too.
    replay = await api.post("/api/auth/refresh", json={"refresh_token": stolen})
    assert (replay.status_code, replay.json()["detail"]) == (401, "refresh_token_reused")
    after = await api.post("/api/auth/refresh", json={"refresh_token": legit["refresh_token"]})
    assert after.status_code == 401


async def test_logout_revokes_the_refresh_token(api: AsyncClient, sms: FakeSms) -> None:
    tokens = await register(api, sms)
    assert (
        await api.post("/api/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    ).status_code == 204
    resp = await api.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 401


async def test_refresh_token_stored_hashed(
    api: AsyncClient, sms: FakeSms, engine: AsyncEngine
) -> None:
    tokens = await register(api, sms)
    async with engine.connect() as conn:
        stored = (await conn.exec_driver_sql("SELECT token_hash FROM refresh_tokens")).scalars()
        assert tokens["refresh_token"] not in list(stored)


async def test_expired_refresh_token_rejected(
    api: AsyncClient, sms: FakeSms, engine: AsyncEngine
) -> None:
    tokens = await register(api, sms)
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "UPDATE refresh_tokens SET expires_at = $1", (datetime.now(UTC) - timedelta(seconds=1),)
        )
    resp = await api.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 401

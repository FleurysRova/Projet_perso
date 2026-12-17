"""Authentication routes. Error ``detail`` values are stable codes, translated by the client."""

from datetime import date, datetime

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.api.deps import ClientIpDep, CurrentUser, RedisDep, SessionDep, SettingsDep
from app.auth import otp, service
from app.core.phone import InvalidPhoneError, normalize_phone

router = APIRouter(tags=["auth"])


class OtpRequest(BaseModel):
    phone: str = Field(max_length=32)
    purpose: otp.OtpPurpose = otp.OtpPurpose.REGISTER


class RegisterRequest(BaseModel):
    phone: str = Field(max_length=32)
    code: str = Field(pattern=r"^\d{6}$")
    username: str = Field(max_length=32)
    password: str = Field(max_length=service.PASSWORD_MAX)
    date_of_birth: date
    accept_terms: bool


class LoginRequest(BaseModel):
    identifier: str = Field(max_length=64, description="numéro de téléphone ou pseudo")
    password: str = Field(max_length=service.PASSWORD_MAX)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int


class MeResponse(BaseModel):
    id: int
    username: str
    phone: str | None
    kyc_level: str
    role: str
    created_at: datetime


def _tokens(pair: service.TokenPair) -> TokenResponse:
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=pair.expires_in,
    )


def _too_many(retry_after_s: int) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        detail="too_many_attempts",
        headers={"Retry-After": str(retry_after_s)},
    )


@router.post("/auth/otp", status_code=status.HTTP_202_ACCEPTED)
async def request_otp(
    body: OtpRequest,
    session: SessionDep,
    redis: RedisDep,
    settings: SettingsDep,
    ip: ClientIpDep,
) -> dict[str, str]:
    if body.purpose is not otp.OtpPurpose.REGISTER:
        # Phone change and withdrawals need a logged-in user: their own routes.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="unsupported_purpose")
    try:
        phone = normalize_phone(body.phone)
    except InvalidPhoneError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_phone") from exc
    # Same answer whether or not the number already has an account (no enumeration).
    already = await service.phone_registered(session, phone)
    try:
        await otp.request_code(
            redis, settings, otp.sms_sender(settings), phone, body.purpose, ip, send=not already
        )
    except otp.OtpRateLimitedError as exc:
        raise _too_many(exc.retry_after_s) from exc
    return {"detail": "code_sent"}


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest, session: SessionDep, redis: RedisDep, settings: SettingsDep
) -> TokenResponse:
    data = service.Registration(**body.model_dump())
    try:
        return _tokens(await service.register(session, redis, settings, data))
    except service.ConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=exc.code) from exc
    except service.ValidationFailedError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.code) from exc


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    session: SessionDep,
    redis: RedisDep,
    settings: SettingsDep,
    ip: ClientIpDep,
) -> TokenResponse:
    try:
        pair = await service.login(session, redis, settings, body.identifier, body.password, ip)
    except service.RateLimitedError as exc:
        raise _too_many(exc.retry_after_s) from exc
    except service.InvalidCredentialsError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=exc.code) from exc
    except service.AccountBannedError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=exc.code) from exc
    return _tokens(pair)


@router.post("/auth/refresh")
async def refresh(
    body: RefreshRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    try:
        return _tokens(await service.refresh_tokens(session, settings, body.refresh_token))
    except service.InvalidRefreshTokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=exc.code) from exc


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, session: SessionDep) -> Response:
    await service.logout(session, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
async def me(user: CurrentUser) -> MeResponse:
    return MeResponse(
        id=user.id,
        username=user.username,
        phone=user.phone,
        kyc_level=user.kyc_level.value,
        role=user.role.value,
        created_at=user.created_at,
    )

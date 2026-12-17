"""Shared FastAPI dependencies: database session, Redis, client IP, current user."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import InvalidTokenError, decode_access_token
from app.models import User, UserRole


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One transaction per request: committed if the route returns, rolled back if it raises."""
    async with request.app.state.session_factory() as session, session.begin():
        yield session


def get_redis(request: Request) -> "Redis":
    redis: Redis = request.app.state.redis
    return redis


def client_ip(request: Request) -> str:
    # Uvicorn runs with --proxy-headers behind nginx: this is the real client IP.
    return request.client.host if request.client else "unknown"


SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated["Redis", Depends(get_redis)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
ClientIpDep = Annotated[str, Depends(client_ip)]

_bearer = HTTPBearer(auto_error=False)


async def current_user(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail="not_authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        claims = decode_access_token(settings, credentials.credentials)
    except InvalidTokenError as exc:
        raise unauthorized from exc
    user = await session.get(User, claims.user_id)
    if user is None:
        raise unauthorized
    if user.is_banned:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="account_banned")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def current_staff(user: CurrentUser) -> User:
    """Moderators: roles admin and support (§10)."""
    if user.role not in (UserRole.ADMIN, UserRole.SUPPORT):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="staff_only")
    return user


CurrentStaff = Annotated[User, Depends(current_staff)]

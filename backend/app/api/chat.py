"""Chat over REST: history, reports, and the moderators' actions (§8, §10).

Error ``detail`` values are stable codes, translated by the client.
"""

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.api.deps import CurrentStaff, CurrentUser, RedisDep, SessionDep
from app.chat import moderation
from app.chat import service as chat
from app.chat.filters import ChatRejectedError
from app.chat.moderation import Moderation, ModerationError
from app.core import ratelimit
from app.models import ReportStatus

router = APIRouter(tags=["chat"])

REPORT_LIMIT = ratelimit.Limit(max_hits=20, window_s=3600)


def _mod(request: Request) -> Moderation:
    state = request.app.state
    return Moderation(state.session_factory, state.redis, state.ws_manager)


def _http(exc: ModerationError) -> HTTPException:
    return HTTPException(exc.status, detail=exc.code)


# --- Players -----------------------------------------------------------------------------


@router.get("/chat/history")
async def get_history(
    channel: str, request: Request, user: CurrentUser, redis: RedisDep
) -> list[dict[str, Any]]:
    """The 50 latest messages of ``chat:global`` or ``chat:game:<code>``, oldest first.

    Every account may read; posting in the Chat Global needs KYC N1.
    """
    try:
        return await chat.history(request.app.state.session_factory, redis, channel)
    except ChatRejectedError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=exc.code) from exc


class ReportRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class ReportResponse(BaseModel):
    report_id: int


@router.post("/chat/messages/{message_id}/report", status_code=status.HTTP_201_CREATED)
async def report_message(
    message_id: int, body: ReportRequest, user: CurrentUser, session: SessionDep, redis: RedisDep
) -> ReportResponse:
    decision = await ratelimit.hit(redis, f"chat-report:{user.id}", REPORT_LIMIT)
    if not decision.allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="rate_limited",
            headers={"Retry-After": str(decision.retry_after_s)},
        )
    try:
        report_id = await moderation.report(session, user, message_id, body.reason.strip())
    except ModerationError as exc:
        raise _http(exc) from exc
    return ReportResponse(report_id=report_id)


# --- Moderators ------------------------------------------------------------------------


class MuteRequest(BaseModel):
    minutes: int = Field(gt=0, le=int(moderation.MAX_MUTE.total_seconds() // 60))
    reason: str = Field(min_length=1, max_length=500)


class BanRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class MuteResponse(BaseModel):
    muted_until: str


@router.get("/moderation/reports")
async def list_reports(
    staff: CurrentStaff,
    session: SessionDep,
    status_: Annotated[ReportStatus, Query(alias="status")] = ReportStatus.OPEN,
) -> list[dict[str, Any]]:
    return await moderation.list_reports(session, status_)


@router.post("/moderation/reports/{report_id}/dismiss", status_code=status.HTTP_204_NO_CONTENT)
async def dismiss_report(report_id: int, staff: CurrentStaff, request: Request) -> None:
    try:
        await moderation.dismiss_report(_mod(request), staff, report_id)
    except ModerationError as exc:
        raise _http(exc) from exc


@router.delete("/moderation/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_message(message_id: int, staff: CurrentStaff, request: Request) -> None:
    try:
        await moderation.delete_message(_mod(request), staff, message_id)
    except ModerationError as exc:
        raise _http(exc) from exc


@router.post("/moderation/users/{user_id}/mute")
async def mute_user(
    user_id: int, body: MuteRequest, staff: CurrentStaff, request: Request
) -> MuteResponse:
    try:
        until = await moderation.mute(
            _mod(request), staff, user_id, timedelta(minutes=body.minutes), body.reason
        )
    except ModerationError as exc:
        raise _http(exc) from exc
    return MuteResponse(muted_until=until.isoformat())


@router.post("/moderation/users/{user_id}/unmute", status_code=status.HTTP_204_NO_CONTENT)
async def unmute_user(user_id: int, staff: CurrentStaff, request: Request) -> None:
    try:
        await moderation.unmute(_mod(request), staff, user_id)
    except ModerationError as exc:
        raise _http(exc) from exc


@router.post("/moderation/users/{user_id}/ban", status_code=status.HTTP_204_NO_CONTENT)
async def ban_user(user_id: int, body: BanRequest, staff: CurrentStaff, request: Request) -> None:
    try:
        await moderation.ban(_mod(request), staff, user_id, body.reason)
    except ModerationError as exc:
        raise _http(exc) from exc


@router.post("/moderation/users/{user_id}/unban", status_code=status.HTTP_204_NO_CONTENT)
async def unban_user(user_id: int, staff: CurrentStaff, request: Request) -> None:
    try:
        await moderation.unban(_mod(request), staff, user_id)
    except ModerationError as exc:
        raise _http(exc) from exc

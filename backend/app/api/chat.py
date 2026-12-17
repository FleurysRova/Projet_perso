"""Chat history over REST: what a client shows when it opens a chat (§8)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from app.api.deps import CurrentUser, RedisDep
from app.chat import service as chat
from app.chat.filters import ChatRejectedError

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("/history")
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

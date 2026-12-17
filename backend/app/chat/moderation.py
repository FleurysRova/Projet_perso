"""Chat moderation (cahier des charges §10): reports by players, actions by staff.

Staff = roles ``admin`` and ``support`` (the moderators). They can delete a
message, mute or ban a player, and lift those sanctions. Staff and system
accounts cannot be sanctioned here: that is an admin matter (step 5).

Every function writes in its own transaction and only then touches Redis and
the sockets. A client that reloads the history right after a deletion
therefore rebuilds it from a database where the message is already hidden.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.auth.service import revoke_all
from app.chat import service as chat
from app.models import (
    ChatMessage,
    ChatReport,
    ReportStatus,
    Sanction,
    SanctionType,
    User,
    UserRole,
)
from app.realtime.manager import ConnectionManager

STAFF_ROLES = frozenset({UserRole.ADMIN, UserRole.SUPPORT})
MAX_MUTE = timedelta(days=30)
CLOSE_BANNED = 4403


class ModerationError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def is_staff(user: User) -> bool:
    return user.role in STAFF_ROLES


# --- Players ------------------------------------------------------------------------


async def report(session: AsyncSession, reporter: User, message_id: int, reason: str) -> int:
    """Report a message; returns the report id. Reporting twice is a no-op."""
    message = await session.get(ChatMessage, message_id)
    if message is None or message.is_deleted:
        raise ModerationError("message_not_found", 404)
    if message.user_id == reporter.id:
        raise ModerationError("cannot_report_own_message")
    report_id = await session.scalar(
        insert(ChatReport)
        .values(message_id=message_id, reporter_id=reporter.id, reason=reason)
        .on_conflict_do_nothing(index_elements=["message_id", "reporter_id"])
        .returning(ChatReport.id)
    )
    if report_id is None:
        report_id = await session.scalar(
            select(ChatReport.id).where(
                ChatReport.message_id == message_id, ChatReport.reporter_id == reporter.id
            )
        )
    assert report_id is not None  # noqa: S101 - inserted or already there
    return report_id


# --- Staff ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Moderation:
    sessions: async_sessionmaker[AsyncSession]
    redis: "Redis"
    manager: ConnectionManager


async def list_reports(
    session: AsyncSession, status: ReportStatus, limit: int = 100
) -> list[dict[str, Any]]:
    author = aliased(User)
    reporter = aliased(User)
    rows = await session.execute(
        select(ChatReport, ChatMessage, author.username, reporter.username)
        .join(ChatMessage, ChatMessage.id == ChatReport.message_id)
        .join(author, author.id == ChatMessage.user_id)
        .join(reporter, reporter.id == ChatReport.reporter_id)
        .where(ChatReport.status == status)
        .order_by(ChatReport.id)
        .limit(limit)
    )
    return [
        {
            "id": r.id,
            "status": r.status.value,
            "reason": r.reason,
            "created_at": r.created_at.isoformat(),
            "reporter": reporter_name,
            "message": {
                "id": m.id,
                "channel": "chat:" + m.channel,
                "user_id": m.user_id,
                "username": author_name,
                "content": m.content,
                "is_deleted": m.is_deleted,
                "created_at": m.created_at.isoformat(),
            },
        }
        for r, m, author_name, reporter_name in rows
    ]


async def dismiss_report(mod: Moderation, staff: User, report_id: int) -> None:
    async with mod.sessions() as session, session.begin():
        result = await session.execute(
            update(ChatReport)
            .where(ChatReport.id == report_id, ChatReport.status == ReportStatus.OPEN)
            .values(
                status=ReportStatus.DISMISSED, handled_by=staff.id, handled_at=datetime.now(UTC)
            )
            .returning(ChatReport.id)
        )
        if result.scalar() is None:
            raise ModerationError("report_not_found", 404)


async def delete_message(mod: Moderation, staff: User, message_id: int) -> None:
    """Hide a message everywhere: database, history cache, open chat windows."""
    async with mod.sessions() as session, session.begin():
        message = await session.get(ChatMessage, message_id, with_for_update=True)
        if message is None:
            raise ModerationError("message_not_found", 404)
        message.is_deleted = True
        await _close_reports(session, staff, [ChatReport.message_id == message_id])
        channel = "chat:" + message.channel

    await chat.drop_history_cache(mod.redis, channel)
    await mod.manager.publish(channel, {"kind": "chat_deleted", "id": message_id})


async def mute(
    mod: Moderation, staff: User, user_id: int, duration: timedelta, reason: str
) -> datetime:
    if not timedelta(0) < duration <= MAX_MUTE:
        raise ModerationError("invalid_duration")
    until = datetime.now(UTC) + duration
    async with mod.sessions() as session, session.begin():
        target = await _target(session, user_id)
        target.muted_until = until
        session.add(
            Sanction(
                user_id=user_id,
                type=SanctionType.MUTE,
                until=until,
                reason=reason,
                admin_id=staff.id,
            )
        )
        await _close_reports_on_author(session, staff, user_id)
    await mod.manager.send_to_user(user_id, {"kind": "muted", "until": until.isoformat()})
    return until


async def unmute(mod: Moderation, staff: User, user_id: int) -> None:
    async with mod.sessions() as session, session.begin():
        target = await _target(session, user_id)
        target.muted_until = None
        await _lift(session, staff, user_id, SanctionType.MUTE)
    await mod.manager.send_to_user(user_id, {"kind": "unmuted"})


async def ban(mod: Moderation, staff: User, user_id: int, reason: str) -> None:
    """Ban: no login, no API call, sockets closed (4403), refresh tokens revoked."""
    async with mod.sessions() as session, session.begin():
        target = await _target(session, user_id)
        target.is_banned = True
        session.add(
            Sanction(user_id=user_id, type=SanctionType.BAN, reason=reason, admin_id=staff.id)
        )
        await revoke_all(session, user_id)
        await _close_reports_on_author(session, staff, user_id)
    await mod.manager.kick_user(user_id, CLOSE_BANNED)


async def unban(mod: Moderation, staff: User, user_id: int) -> None:
    async with mod.sessions() as session, session.begin():
        target = await _target(session, user_id)
        target.is_banned = False
        await _lift(session, staff, user_id, SanctionType.BAN)


# --- Helpers ---------------------------------------------------------------------------


async def _target(session: AsyncSession, user_id: int) -> User:
    target = await session.get(User, user_id, with_for_update=True)
    if target is None:
        raise ModerationError("user_not_found", 404)
    if target.role is not UserRole.PLAYER:
        raise ModerationError("cannot_sanction_staff", 403)
    return target


async def _close_reports(session: AsyncSession, staff: User, where: list[Any]) -> None:
    await session.execute(
        update(ChatReport)
        .where(ChatReport.status == ReportStatus.OPEN, *where)
        .values(status=ReportStatus.ACTIONED, handled_by=staff.id, handled_at=datetime.now(UTC))
    )


async def _close_reports_on_author(session: AsyncSession, staff: User, user_id: int) -> None:
    authored = select(ChatMessage.id).where(ChatMessage.user_id == user_id)
    await _close_reports(session, staff, [ChatReport.message_id.in_(authored)])


async def _lift(session: AsyncSession, staff: User, user_id: int, kind: SanctionType) -> None:
    await session.execute(
        update(Sanction)
        .where(Sanction.user_id == user_id, Sanction.type == kind, Sanction.lifted_at.is_(None))
        .values(lifted_at=datetime.now(UTC), lifted_by=staff.id)
    )

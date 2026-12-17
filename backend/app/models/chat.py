"""Chat messages, reports and sanctions (cahier des charges §9 and §10)."""

from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import ReportStatus, SanctionType, str_enum


class ChatMessage(Base):
    """One message, as shown (already filtered).

    ``channel`` uses the names of §9: ``global``, ``game:<code>``, later
    ``match:<id>``. Moderators hide a message with ``is_deleted``; it stays in
    the table as evidence for reports and sanctions.
    """

    __tablename__ = "chat_messages"
    __table_args__ = (
        # History of a channel: the latest messages first.
        Index("ix_chat_messages_channel_id", "channel", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    channel: Mapped[str] = mapped_column(String(40))
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # 300 characters at most when typed; masking phone numbers can lengthen it.
    content: Mapped[str] = mapped_column(String(1000))
    is_deleted: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ChatReport(Base):
    """A player reports a message; a moderator then acts on it or dismisses it."""

    __tablename__ = "chat_reports"
    __table_args__ = (
        # One report per player and message: reporting twice does not add weight.
        UniqueConstraint("message_id", "reporter_id"),
        Index("ix_chat_reports_status_id", "status", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chat_messages.id", ondelete="CASCADE")
    )
    reporter_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str] = mapped_column(String(200))
    status: Mapped[ReportStatus] = mapped_column(
        str_enum(ReportStatus, "report_status"), server_default=ReportStatus.OPEN.value
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    handled_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    handled_at: Mapped[datetime | None]


class Sanction(Base):
    """History of the sanctions of an account (§9).

    The effective state lives on ``users`` (``muted_until``, ``is_banned``) so
    every request checks it with the row it already loads; this table says who
    did what, when and why. ``admin_id`` is NULL for automatic sanctions.
    """

    __tablename__ = "sanctions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[SanctionType] = mapped_column(str_enum(SanctionType, "sanction_type"))
    until: Mapped[datetime | None]  # NULL: until lifted
    reason: Mapped[str] = mapped_column(String(500))
    admin_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    lifted_at: Mapped[datetime | None]
    lifted_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))

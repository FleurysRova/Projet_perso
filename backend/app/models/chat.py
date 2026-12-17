"""Chat messages (cahier des charges §9, table chat_messages)."""

from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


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

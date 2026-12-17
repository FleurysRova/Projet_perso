"""Game configurations and matches (cahier des charges §9, « Jeux et matchs »).

Only the columns the financial layer needs at step 2; match_events and
loto_cards arrive with the game engine (step 4) and Loto (step 8).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import MatchMode, MatchStatus, PlayerResult, str_enum


class GameConfig(Base):
    """Versioned rules of a game: an admin change inserts a new version."""

    __tablename__ = "game_configs"
    __table_args__ = (
        CheckConstraint("commission_bps BETWEEN 0 AND 10000", name="commission_bps_range"),
        CheckConstraint("min_players >= 1 AND max_players >= min_players", name="players_range"),
        CheckConstraint("turn_timeout_sec > 0", name="turn_timeout_positive"),
        CheckConstraint("reconnect_grace_sec BETWEEN 15 AND 60", name="reconnect_grace_range"),
    )

    game_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(String(64))
    stake_tiers: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    min_players: Mapped[int] = mapped_column(SmallInteger)
    max_players: Mapped[int] = mapped_column(SmallInteger)
    commission_bps: Mapped[int]
    turn_timeout_sec: Mapped[int]
    reconnect_grace_sec: Mapped[int] = mapped_column(server_default="30")
    payout_shares_json: Mapped[dict[str, Any]]
    rules_json: Mapped[dict[str, Any]]
    is_active: Mapped[bool] = mapped_column(server_default="true")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (
        ForeignKeyConstraint(
            ["game_code", "config_version"],
            ["game_configs.game_code", "game_configs.version"],
            name="fk_matches_game_config",
        ),
        CheckConstraint("stake_amount >= 0", name="stake_non_negative"),
        CheckConstraint("total_pot >= 0", name="total_pot_non_negative"),
        CheckConstraint("commission_bps BETWEEN 0 AND 10000", name="commission_bps_range"),
        CheckConstraint(
            "commission_amount >= 0 AND commission_amount <= total_pot",
            name="commission_amount_range",
        ),
        CheckConstraint("mode = 'PAID' OR stake_amount = 0", name="practice_is_free"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    game_code: Mapped[str] = mapped_column(String(32))
    config_version: Mapped[int]
    mode: Mapped[MatchMode] = mapped_column(str_enum(MatchMode, "match_mode"))
    status: Mapped[MatchStatus] = mapped_column(
        str_enum(MatchStatus, "match_status"), server_default=MatchStatus.WAITING.value
    )
    stake_amount: Mapped[int] = mapped_column(BigInteger)
    total_pot: Mapped[int] = mapped_column(BigInteger, server_default="0")
    commission_bps: Mapped[int]
    commission_amount: Mapped[int] = mapped_column(BigInteger, server_default="0")
    seed_hash: Mapped[str | None] = mapped_column(String(64))
    seed: Mapped[str | None] = mapped_column(String(128))
    state_snapshot_json: Mapped[dict[str, Any] | None]
    last_seq: Mapped[int] = mapped_column(BigInteger, server_default="0")
    owner_worker: Mapped[str | None] = mapped_column(String(128))
    rematch_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("matches.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    cancel_reason: Mapped[str | None] = mapped_column(Text)


class MatchPlayer(Base):
    __tablename__ = "match_players"
    __table_args__ = (
        UniqueConstraint("match_id", "user_id"),
        CheckConstraint("is_bot OR user_id IS NOT NULL", name="human_has_user"),
        CheckConstraint("stake_amount >= 0", name="stake_non_negative"),
        CheckConstraint("payout_amount >= 0", name="payout_non_negative"),
    )

    match_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("matches.id", ondelete="RESTRICT"), primary_key=True
    )
    seat_number: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    team: Mapped[int | None] = mapped_column(SmallInteger)
    stake_amount: Mapped[int] = mapped_column(BigInteger)
    result: Mapped[PlayerResult | None] = mapped_column(str_enum(PlayerResult, "player_result"))
    rank: Mapped[int | None] = mapped_column(SmallInteger)
    payout_amount: Mapped[int] = mapped_column(BigInteger, server_default="0")
    is_bot: Mapped[bool] = mapped_column(server_default="false")

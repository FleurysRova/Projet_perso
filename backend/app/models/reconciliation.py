"""Result of each ledger / wallets reconciliation (cahier des charges §7)."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        # At most one scheduled run per day, even with several workers.
        Index(
            "uq_reconciliation_runs_scheduled_day",
            "run_date",
            unique=True,
            postgresql_where=text("trigger = 'scheduled'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_date: Mapped[date]
    trigger: Mapped[str] = mapped_column(String(16))  # scheduled | manual
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime] = mapped_column(server_default=func.now())
    wallets_checked: Mapped[int]
    balances_total: Mapped[int] = mapped_column(BigInteger)
    ledger_total: Mapped[int] = mapped_column(BigInteger)
    discrepancy_count: Mapped[int]
    # The first discrepancies only (see MAX_REPORTED), for the admin alert.
    discrepancies_json: Mapped[list[dict[str, Any]]]
    ok: Mapped[bool]

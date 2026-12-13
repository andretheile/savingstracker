"""Insights domain — value snapshots, budgets and sent-alert bookkeeping."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from savingstracker.core.base_model import Base, TimestampMixin, UUIDMixin, UUIDType


class AccountValueSnapshot(UUIDMixin, TimestampMixin, Base):
    """Cash balance and securities value of one account on one day (one row per day)."""

    __tablename__ = "account_value_snapshots"
    __table_args__ = (UniqueConstraint("account_id", "snapshot_date"),)

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    cash_balance: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    securities_value: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)


class Budget(UUIDMixin, TimestampMixin, Base):
    """Monthly spending limit for one expense category."""

    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("user_id", "category_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False
    )
    monthly_limit: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)


class AlertLog(UUIDMixin, TimestampMixin, Base):
    """A budget or subscription alert that was already sent (sent once per key)."""

    __tablename__ = "alert_log"
    __table_args__ = (UniqueConstraint("user_id", "kind", "alert_key"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    alert_key: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")

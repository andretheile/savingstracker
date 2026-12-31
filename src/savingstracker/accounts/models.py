"""Account domain — SQLAlchemy model."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from savingstracker.core.base_model import Base, TimestampMixin, UUIDMixin, UUIDType


class Account(UUIDMixin, TimestampMixin, Base):
    """A bank account belonging to a user."""

    __tablename__ = "accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    iban: Mapped[str | None] = mapped_column(String(34), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    initial_balance: Mapped[float] = mapped_column(
        Numeric(precision=12, scale=2), nullable=False, default=0
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    include_in_household: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    is_depot: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Market value of the securities held in a depot (None when unknown / not a depot).
    securities_value: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    securities_value_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    user = relationship("User", back_populates="accounts")
    transactions = relationship("Transaction", back_populates="account", lazy="selectin")

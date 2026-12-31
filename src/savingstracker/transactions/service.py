"""Transaction service — Transaction management, hashing, deduplication, and search."""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from savingstracker.classification.service import classify_transaction
from savingstracker.transactions.models import Transaction

if TYPE_CHECKING:
    from savingstracker.banking.adapters.base import RawTransaction


def generate_import_hash(
    account_id: uuid.UUID,
    tx_date: date,
    amount: Decimal | float,
    description: str,
) -> str:
    """Generate SHA256 deduplication hash for a transaction."""
    raw = f"{account_id}:{tx_date.isoformat()}:{float(amount):.2f}:{description.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_external_import_hash(account_id: uuid.UUID, external_id: str) -> str:
    """Dedup hash for bookings that carry a stable bank-side id."""
    raw = f"{account_id}:ext:{external_id.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def add_transaction(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    tx_date: date,
    amount: float | Decimal,
    description: str,
    counterparty: str = "",
    reference: str = "",
    category_id: uuid.UUID | None = None,
    bank_connection_id: uuid.UUID | None = None,
    auto_classify: bool = True,
    external_id: str | None = None,
) -> Transaction:
    """Add a new transaction and optionally run classification rules."""
    if external_id and external_id.strip():
        imp_hash = generate_external_import_hash(account_id, external_id)
    else:
        imp_hash = generate_import_hash(account_id, tx_date, Decimal(str(amount)), description)

    # Check for duplicate
    existing = await session.execute(
        select(Transaction).where(Transaction.import_hash == imp_hash)
    )
    stored = existing.scalar_one_or_none()
    if stored:
        # A later import can know more about the same booking, such as the other account's IBAN.
        if len(reference) > len(stored.reference) and reference.startswith(stored.reference):
            stored.reference = reference
        raise ValueError("Duplicate transaction detected.")

    tx = Transaction(
        account_id=account_id,
        category_id=category_id,
        bank_connection_id=bank_connection_id,
        transaction_date=tx_date,
        amount=amount,
        description=description,
        counterparty=counterparty,
        reference=reference,
        import_hash=imp_hash,
        is_manually_classified=category_id is not None,
    )
    session.add(tx)
    await session.flush()

    if auto_classify and tx.category_id is None:
        matched_category = await classify_transaction(session, tx, user_id)
        if matched_category:
            tx.category_id = matched_category
            await session.flush()

    return tx


async def add_bookings(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    bookings: Sequence[RawTransaction],
    *,
    bank_connection_id: uuid.UUID | None = None,
    auto_classify: bool = True,
) -> list[Transaction]:
    """Store what a bank or a file says about an account; return the bookings that were new.

    A booking is known if its source has brought it before, or if another kind of source has: the
    bank's interface and a CSV file describe the same payment in different words. Between those two
    the day and the amount decide, one for one, so two equal payments on a day stay two.
    """
    added = []
    for booking in await _without_twins(session, account_id, bookings):
        try:
            tx = await add_transaction(
                session,
                user_id=user_id,
                account_id=account_id,
                tx_date=booking.transaction_date,
                amount=booking.amount,
                description=booking.description,
                counterparty=booking.counterparty,
                reference=booking.reference,
                bank_connection_id=bank_connection_id,
                auto_classify=auto_classify,
                external_id=booking.external_id,
            )
        except ValueError:
            continue  # its source has brought it before
        added.append(tx)
    return added


async def _without_twins(
    session: AsyncSession, account_id: uuid.UUID, bookings: Sequence[RawTransaction]
) -> list[RawTransaction]:
    """Leave out the bookings that a source of the other kind has brought: one that gives each
    booking an id (CSV files), or one that does not (FinTS, CAMT files)."""
    if not bookings:
        return []
    days = [booking.transaction_date for booking in bookings]
    stored = await session.execute(
        select(Transaction).where(
            Transaction.account_id == account_id,
            Transaction.transaction_date.between(min(days), max(days)),
        )
    )
    known: set[str | None] = set()
    twins: dict[tuple[bool, date, Decimal], list[Transaction]] = defaultdict(list)
    for tx in stored.scalars():
        amount = Decimal(str(tx.amount))
        by_words = generate_import_hash(account_id, tx.transaction_date, amount, tx.description)
        known.add(tx.import_hash)
        twins[tx.import_hash != by_words, tx.transaction_date, amount].append(tx)

    def is_known(booking: RawTransaction) -> bool:
        if booking.external_id:
            return generate_external_import_hash(account_id, booking.external_id) in known
        words = (booking.transaction_date, booking.amount, booking.description)
        return generate_import_hash(account_id, *words) in known

    kept = [booking for booking in bookings if is_known(booking)]
    rest = [booking for booking in bookings if not is_known(booking)]
    # Of several payments with one day and amount, those with the same name belong together.
    for same_name in (True, False):
        alone = []
        for booking in rest:
            key = (not booking.external_id, booking.transaction_date, Decimal(str(booking.amount)))
            twin = next(
                (
                    tx
                    for tx in twins[key]
                    if not same_name or tx.counterparty.casefold() == booking.counterparty.casefold()
                ),
                None,
            )
            if twin is None:
                alone.append(booking)
            else:
                twins[key].remove(twin)
        rest = alone
    return kept + rest


async def list_transactions(
    session: AsyncSession,
    user_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 500,
) -> Sequence[Transaction]:
    """Query transactions with optional filtering, scoped to a household when user_id is set."""
    from savingstracker.accounts.models import Account

    stmt = select(Transaction).options(
        selectinload(Transaction.account),
        selectinload(Transaction.category),
    )
    if user_id is not None:
        stmt = stmt.join(Account, Transaction.account_id == Account.id).where(Account.user_id == user_id)
    if account_id:
        stmt = stmt.where(Transaction.account_id == account_id)
    if category_id:
        stmt = stmt.where(Transaction.category_id == category_id)
    if start_date:
        stmt = stmt.where(Transaction.transaction_date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.transaction_date <= end_date)

    stmt = stmt.order_by(Transaction.transaction_date.desc()).limit(limit)
    result = await session.execute(stmt)
    return result.scalars().all()

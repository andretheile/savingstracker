"""Net worth over time, recurring-payment detection, category budgets and their alerts."""

from __future__ import annotations

import re
import statistics
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.accounts.models import Account
from savingstracker.balance_sheets.service import generate_balance_sheet
from savingstracker.classification.models import Category
from savingstracker.insights.models import AccountValueSnapshot, AlertLog, Budget
from savingstracker.transactions.models import Transaction

CENT = Decimal("0.01")


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def month_end(day: date) -> date:
    nxt = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def month_start(day: date) -> date:
    return day.replace(day=1)


# ── Account value snapshots ────────────────────────────────────────────────


async def ledger_balance(session: AsyncSession, account: Account, upto: date | None = None) -> Decimal:
    stmt = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
        Transaction.account_id == account.id
    )
    if upto is not None:
        stmt = stmt.where(Transaction.transaction_date <= upto)
    tx_sum = (await session.execute(stmt)).scalar() or 0
    return _money(Decimal(str(account.initial_balance or 0)) + Decimal(str(tx_sum)))


async def set_securities_value(
    session: AsyncSession, account: Account, value: Decimal | None, at: datetime | None = None
) -> None:
    """Store a depot's current market value (None leaves the last known value untouched)."""
    if value is None:
        return
    account.securities_value = _money(value)
    account.securities_value_at = at or datetime.now(UTC)
    await session.flush()


async def snapshot_user_accounts(
    session: AsyncSession, user_id: uuid.UUID, on: date | None = None
) -> int:
    """Record today's cash balance and securities value for every active account (upsert)."""
    day = on or date.today()
    accounts = (
        (
            await session.execute(
                select(Account).where(Account.user_id == user_id, Account.is_active.is_(True))
            )
        )
        .scalars()
        .all()
    )
    written = 0
    for acc in accounts:
        cash = await ledger_balance(session, acc)
        snap = (
            await session.execute(
                select(AccountValueSnapshot).where(
                    AccountValueSnapshot.account_id == acc.id,
                    AccountValueSnapshot.snapshot_date == day,
                )
            )
        ).scalar_one_or_none()
        if snap is None:
            snap = AccountValueSnapshot(account_id=acc.id, snapshot_date=day)
            session.add(snap)
        snap.cash_balance = cash
        snap.securities_value = (
            _money(acc.securities_value) if acc.securities_value is not None else None
        )
        written += 1
    await session.flush()
    return written


# ── Net worth over time ────────────────────────────────────────────────────


@dataclass
class NetWorthPoint:
    date: date
    cash: Decimal
    securities: Decimal
    total: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "cash": float(self.cash),
            "securities": float(self.securities),
            "total": float(self.total),
        }


async def net_worth_history(
    session: AsyncSession, user_id: uuid.UUID, months: int = 12, today: date | None = None
) -> list[NetWorthPoint]:
    """Month-end net worth over all active accounts; the last point is today.

    Cash is rebuilt from the ledger (initial balance + bookings up to that day). Securities use
    the latest stored snapshot on or before that day, so they start when depot values were
    first synced.
    """
    today = today or date.today()
    months = max(1, min(int(months), 120))
    accounts = (
        (
            await session.execute(
                select(Account).where(Account.user_id == user_id, Account.is_active.is_(True))
            )
        )
        .scalars()
        .all()
    )
    if not accounts:
        return []
    ids = [a.id for a in accounts]

    rows = (
        await session.execute(
            select(Transaction.account_id, Transaction.transaction_date, Transaction.amount)
            .where(Transaction.account_id.in_(ids))
            .order_by(Transaction.transaction_date)
        )
    ).all()
    snaps = (
        await session.execute(
            select(
                AccountValueSnapshot.account_id,
                AccountValueSnapshot.snapshot_date,
                AccountValueSnapshot.securities_value,
            )
            .where(
                AccountValueSnapshot.account_id.in_(ids),
                AccountValueSnapshot.securities_value.is_not(None),
            )
            .order_by(AccountValueSnapshot.snapshot_date)
        )
    ).all()

    first_data = min(
        [r[1] for r in rows[:1]] + [s[1] for s in snaps[:1]] or [today]
    )
    points: list[date] = []
    cursor = month_end(today.replace(day=1) - timedelta(days=1))
    for _ in range(months - 1):
        if cursor < month_start(first_data):
            break
        points.append(cursor)
        cursor = month_end(cursor.replace(day=1) - timedelta(days=1))
    points.reverse()
    points.append(today)

    tx_by_acc: dict[uuid.UUID, list[tuple[date, Decimal]]] = defaultdict(list)
    for acc_id, day, amount in rows:
        tx_by_acc[acc_id].append((day, Decimal(str(amount))))
    snaps_by_acc: dict[uuid.UUID, list[tuple[date, Decimal]]] = defaultdict(list)
    for acc_id, day, value in snaps:
        snaps_by_acc[acc_id].append((day, Decimal(str(value))))

    result: list[NetWorthPoint] = []
    for point in points:
        cash = Decimal("0")
        securities = Decimal("0")
        for acc in accounts:
            cash += Decimal(str(acc.initial_balance or 0)) + sum(
                (amt for day, amt in tx_by_acc.get(acc.id, []) if day <= point), Decimal("0")
            )
            if point == today and acc.securities_value is not None:
                securities += Decimal(str(acc.securities_value))
                continue
            known = [val for day, val in snaps_by_acc.get(acc.id, []) if day <= point]
            if known:
                securities += known[-1]
        result.append(
            NetWorthPoint(
                date=point,
                cash=_money(cash),
                securities=_money(securities),
                total=_money(cash + securities),
            )
        )
    return result


# ── Recurring payments (subscriptions) ─────────────────────────────────────

# Payment processors whose counterparty hides the merchant: use the booking text instead.
_PROCESSORS = ("paypal", "klarna", "sumup", "stripe", "adyen", "google payment", "apple")
_STOPWORDS = {
    "sepa", "lastschrift", "basislastschrift", "kartenzahlung", "karte", "zahlung", "ihr",
    "einkauf", "bei", "pp", "fuer", "für", "von", "vom", "und", "the", "der", "die", "das",
    "mandat", "ref", "end", "eref", "mref", "cred", "svwz", "abwa", "gmbh", "inc", "ltd",
    "europe", "sarl", "s.a.r.l", "sca", "et", "cie", "debitk", "visa", "mastercard", "folgenr",
    "verfalld", "umsatz", "online", "www", "com", "de",
}
_WORD_RE = re.compile(r"[a-zäöüß][a-zäöüß&+.'-]{2,}")

CADENCES: tuple[tuple[str, int, int, Decimal], ...] = (
    # name, min days, max days, months per payment (for monthly cost)
    ("weekly", 6, 8, Decimal(12) / Decimal(52)),
    ("monthly", 26, 35, Decimal(1)),
    ("quarterly", 84, 98, Decimal(3)),
    ("yearly", 350, 380, Decimal(12)),
)
AMOUNT_TOLERANCE = Decimal("0.05")


def merchant_key(counterparty: str, description: str) -> tuple[str, str]:
    """Return (grouping key, display name) for a booking."""
    cp = (counterparty or "").strip()
    source = cp
    if not cp or any(p in cp.lower() for p in _PROCESSORS):
        source = description or cp
    words = [w.strip(".'-") for w in _WORD_RE.findall(source.lower())]
    words = [w for w in words if w and w not in _STOPWORDS and not any(p == w for p in _PROCESSORS)]
    key = " ".join(words[:3])
    display = cp if source is cp and cp else " ".join(w.capitalize() for w in words[:3])
    return key, (display or source or "Unknown")[:80]


def _close(a: Decimal, b: Decimal) -> bool:
    ref = max(abs(a), abs(b), Decimal("0.01"))
    return abs(a - b) / ref <= AMOUNT_TOLERANCE


@dataclass
class RecurringPayment:
    key: str
    name: str
    cadence: str
    amount: Decimal
    monthly_cost: Decimal
    occurrences: int
    first_date: date
    last_date: date
    next_date: date
    category_name: str = "Uncategorized"
    account_name: str = ""
    is_new: bool = False
    previous_amount: Decimal | None = None
    price_changed_on: date | None = None

    @property
    def price_increased(self) -> bool:
        return self.previous_amount is not None and self.amount > self.previous_amount

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for k in ("amount", "monthly_cost", "previous_amount"):
            data[k] = float(data[k]) if data[k] is not None else None
        for k in ("first_date", "last_date", "next_date", "price_changed_on"):
            data[k] = data[k].isoformat() if data[k] is not None else None
        data["price_increased"] = self.price_increased
        return data


def _detect_series(
    bookings: list[tuple[date, Decimal]], today: date
) -> tuple[str, Decimal, date, Decimal | None, date | None] | None:
    """(cadence, months_per_payment, next_date, previous_amount, change_date) or None."""
    bookings = sorted(bookings)
    # Several bookings on one day (split payments) count once, summed.
    per_day: dict[date, Decimal] = defaultdict(Decimal)
    for day, amount in bookings:
        per_day[day] += amount
    days = sorted(per_day)
    amounts = [per_day[d] for d in days]
    if len(days) < 2:
        return None
    gaps = [(b - a).days for a, b in zip(days, days[1:], strict=False)]
    median_gap = statistics.median(gaps)
    cadence = next((c for c in CADENCES if c[1] <= median_gap <= c[2]), None)
    if cadence is None:
        return None
    name, lo, hi, months_per = cadence
    min_count = 2 if name == "yearly" else 3
    if len(days) < min_count:
        return None
    off = sum(1 for g in gaps if not lo <= g <= hi)
    if off > (1 if len(gaps) >= 4 else 0):
        return None

    # Amounts: one level, or one older level followed by the current level (price change).
    latest = amounts[-1]
    split = len(amounts)
    while split > 0 and _close(amounts[split - 1], latest):
        split -= 1
    previous_amount: Decimal | None = None
    change_date: date | None = None
    if split > 0:
        older = amounts[:split]
        if not all(_close(a, older[-1]) for a in older):
            return None
        if len(amounts) - split < 1 or split < 1:
            return None
        previous_amount = older[-1]
        change_date = days[split]

    next_date = days[-1] + timedelta(days=round(median_gap))
    # Stopped subscriptions: nothing booked for 1.5 periods.
    if (today - days[-1]).days > median_gap * 1.5 + 3:
        return None
    return name, months_per, next_date, previous_amount, change_date


async def detect_recurring_payments(
    session: AsyncSession,
    user_id: uuid.UUID,
    today: date | None = None,
    lookback_days: int = 400,
) -> list[RecurringPayment]:
    """Find subscriptions and other fixed recurring payments in the last ~13 months."""
    today = today or date.today()
    since = today - timedelta(days=lookback_days)
    rows = (
        await session.execute(
            select(Transaction, Category, Account)
            .join(Account, Transaction.account_id == Account.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(
                Account.user_id == user_id,
                Account.is_active.is_(True),
                Account.is_depot.is_(False),
                Transaction.amount < 0,
                Transaction.exclude_from_totals.is_(False),
                Transaction.transaction_date >= since,
                Transaction.transaction_date <= today,
            )
        )
    ).all()

    groups: dict[str, list[tuple[Transaction, Category | None, Account]]] = defaultdict(list)
    names: dict[str, str] = {}
    for tx, cat, acc in rows:
        if cat is not None and cat.direction == "transfer":
            continue
        key, display = merchant_key(tx.counterparty, tx.description)
        if not key:
            continue
        groups[f"{acc.id}:{key}"].append((tx, cat, acc))
        names.setdefault(f"{acc.id}:{key}", display)

    found: list[RecurringPayment] = []
    for gkey, items in groups.items():
        series = [(tx.transaction_date, -Decimal(str(tx.amount))) for tx, _c, _a in items]
        detected = _detect_series(series, today)
        if detected is None:
            continue
        cadence, months_per, next_date, previous, changed_on = detected
        items.sort(key=lambda it: it[0].transaction_date)
        last_tx, last_cat, acc = items[-1]
        last_day = last_tx.transaction_date
        amount = sum(
            (-Decimal(str(tx.amount)) for tx, _c, _a in items if tx.transaction_date == last_day),
            Decimal("0"),
        )
        first = items[0][0].transaction_date
        found.append(
            RecurringPayment(
                key=gkey.split(":", 1)[1],
                name=names[gkey],
                cadence=cadence,
                amount=_money(amount),
                monthly_cost=_money(amount / months_per),
                occurrences=len({tx.transaction_date for tx, _c, _a in items}),
                first_date=first,
                last_date=last_day,
                next_date=next_date,
                category_name=last_cat.name if last_cat else "Uncategorized",
                account_name=acc.name,
                is_new=cadence != "yearly" and (today - first).days <= 120,
                previous_amount=_money(previous) if previous is not None else None,
                price_changed_on=changed_on,
            )
        )
    found.sort(key=lambda r: r.monthly_cost, reverse=True)
    return found


# ── Budgets ────────────────────────────────────────────────────────────────


@dataclass
class BudgetStatus:
    id: uuid.UUID
    category_id: uuid.UUID
    category_name: str
    icon: str
    monthly_limit: Decimal
    spent: Decimal
    month: date
    pct: Decimal = field(default=Decimal("0"))

    @property
    def remaining(self) -> Decimal:
        return self.monthly_limit - self.spent

    @property
    def status(self) -> str:
        if self.pct >= 100:
            return "over"
        if self.pct >= 80:
            return "warning"
        return "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "category_id": str(self.category_id),
            "category_name": self.category_name,
            "icon": self.icon,
            "monthly_limit": float(self.monthly_limit),
            "spent": float(self.spent),
            "remaining": float(self.remaining),
            "pct": float(self.pct),
            "status": self.status,
            "month": self.month.strftime("%Y-%m"),
        }


class BudgetError(ValueError):
    """Invalid budget input (unknown category, non-expense category, bad limit)."""


async def _resolve_category(session: AsyncSession, category: str | uuid.UUID) -> Category:
    cat: Category | None = None
    if isinstance(category, uuid.UUID):
        cat = await session.get(Category, category)
    else:
        raw = str(category).strip()
        try:
            cat = await session.get(Category, uuid.UUID(raw))
        except ValueError:
            cat = (
                (
                    await session.execute(
                        select(Category).where(func.lower(Category.name) == raw.lower()).limit(1)
                    )
                )
                .scalars()
                .first()
            )
    if cat is None:
        raise BudgetError(f"Category not found: {category!s}")
    if cat.direction != "expense":
        raise BudgetError(f"Budgets need an expense category; {cat.name!r} is {cat.direction}.")
    return cat


async def set_budget(
    session: AsyncSession, user_id: uuid.UUID, category: str | uuid.UUID, monthly_limit: Any
) -> Budget:
    try:
        limit = _money(monthly_limit)
    except Exception as exc:  # noqa: BLE001 - decimal conversion errors vary
        raise BudgetError(f"Invalid monthly limit: {monthly_limit!r}") from exc
    if limit <= 0:
        raise BudgetError("The monthly limit must be greater than 0.")
    cat = await _resolve_category(session, category)
    budget = (
        await session.execute(
            select(Budget).where(Budget.user_id == user_id, Budget.category_id == cat.id)
        )
    ).scalar_one_or_none()
    if budget is None:
        budget = Budget(user_id=user_id, category_id=cat.id, monthly_limit=limit)
        session.add(budget)
    else:
        budget.monthly_limit = limit
    await session.flush()
    return budget


async def delete_budget(
    session: AsyncSession, user_id: uuid.UUID, budget_or_category: str | uuid.UUID
) -> bool:
    raw = str(budget_or_category).strip()
    budget: Budget | None = None
    try:
        ident = uuid.UUID(raw)
        budget = (
            await session.execute(
                select(Budget).where(
                    Budget.user_id == user_id,
                    (Budget.id == ident) | (Budget.category_id == ident),
                )
            )
        ).scalars().first()
    except ValueError:
        cat = (
            (
                await session.execute(
                    select(Category).where(func.lower(Category.name) == raw.lower()).limit(1)
                )
            )
            .scalars()
            .first()
        )
        if cat is not None:
            budget = (
                await session.execute(
                    select(Budget).where(Budget.user_id == user_id, Budget.category_id == cat.id)
                )
            ).scalar_one_or_none()
    if budget is None:
        return False
    await session.delete(budget)
    await session.flush()
    return True


async def budget_statuses(
    session: AsyncSession, user_id: uuid.UUID, month: date | None = None
) -> list[BudgetStatus]:
    """Each budget with this month's household spending (same numbers as the balance sheet)."""
    month = month_start(month or date.today())
    rows = (
        await session.execute(
            select(Budget, Category)
            .join(Category, Budget.category_id == Category.id)
            .where(Budget.user_id == user_id)
            .order_by(Category.sort_order, Category.name)
        )
    ).all()
    if not rows:
        return []
    sheet = await generate_balance_sheet(session, user_id, month, month_end(month))
    spent_by_name = {item.category_name: item.amount for item in sheet.expense_items}
    statuses = []
    for budget, cat in rows:
        limit = _money(budget.monthly_limit)
        spent = _money(spent_by_name.get(cat.name, 0))
        pct = (spent / limit * 100).quantize(Decimal("0.1")) if limit > 0 else Decimal("0")
        statuses.append(
            BudgetStatus(
                id=budget.id,
                category_id=cat.id,
                category_name=cat.name,
                icon=cat.icon,
                monthly_limit=limit,
                spent=spent,
                month=month,
                pct=pct,
            )
        )
    return statuses


# ── Alerts (sent once per key) ─────────────────────────────────────────────

BASELINE_KIND = "baseline"


@dataclass
class Alert:
    kind: str  # budget | subscription
    key: str
    message: str


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def budget_alerts(statuses: list[BudgetStatus]) -> list[Alert]:
    alerts = []
    for st in statuses:
        month = st.month.strftime("%Y-%m")
        if st.pct >= 100:
            alerts.append(
                Alert(
                    "budget",
                    f"{month}:{st.category_id}:100",
                    f"{st.icon} {st.category_name}: budget exceeded — {_eur(st.spent)} of "
                    f"{_eur(st.monthly_limit)} spent this month.",
                )
            )
        elif st.pct >= 80:
            alerts.append(
                Alert(
                    "budget",
                    f"{month}:{st.category_id}:80",
                    f"{st.icon} {st.category_name}: {st.pct:.0f}% of the monthly budget used "
                    f"({_eur(st.spent)} of {_eur(st.monthly_limit)}).",
                )
            )
    return alerts


def subscription_alerts(payments: list[RecurringPayment], today: date) -> list[Alert]:
    alerts = []
    for p in payments:
        if p.is_new and p.previous_amount is None:
            alerts.append(
                Alert(
                    "subscription",
                    f"new:{p.key}",
                    f"🔁 New {p.cadence} payment: {p.name} — {_eur(p.amount)} "
                    f"(about {_eur(p.monthly_cost)} a month).",
                )
            )
        if (
            p.price_increased
            and p.price_changed_on is not None
            and (today - p.price_changed_on).days <= 60
        ):
            alerts.append(
                Alert(
                    "subscription",
                    f"price:{p.key}:{p.amount}",
                    f"📈 {p.name} costs more: {_eur(p.previous_amount or Decimal(0))} → "
                    f"{_eur(p.amount)} per {p.cadence.removesuffix('ly') or 'period'}.",
                )
            )
    return alerts


async def collect_new_alerts(
    session: AsyncSession, user_id: uuid.UUID, today: date | None = None
) -> list[Alert]:
    """Alerts not sent before; they are logged as sent.

    The first run for a household logs every current subscription alert silently, so
    switching the feature on does not announce subscriptions that have run for months.
    """
    today = today or date.today()
    sent = set(
        (
            await session.execute(
                select(AlertLog.kind, AlertLog.alert_key).where(AlertLog.user_id == user_id)
            )
        ).all()
    )
    first_run = not any(kind == BASELINE_KIND for kind, _k in sent)

    sub_alerts = subscription_alerts(await detect_recurring_payments(session, user_id, today), today)
    bud_alerts = budget_alerts(await budget_statuses(session, user_id, today))

    if first_run:
        session.add(AlertLog(user_id=user_id, kind=BASELINE_KIND, alert_key=today.isoformat()))
        for alert in sub_alerts:
            if (alert.kind, alert.key) not in sent:
                session.add(
                    AlertLog(user_id=user_id, kind=alert.kind, alert_key=alert.key, message="")
                )
                sent.add((alert.kind, alert.key))
        sub_alerts = []

    fresh: list[Alert] = []
    for alert in bud_alerts + sub_alerts:
        if (alert.kind, alert.key) in sent:
            continue
        sent.add((alert.kind, alert.key))
        session.add(
            AlertLog(user_id=user_id, kind=alert.kind, alert_key=alert.key, message=alert.message)
        )
        fresh.append(alert)
    await session.flush()
    return fresh

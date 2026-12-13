"""Stateful domain CLI commands (``tx``, ``account``, ``kpi``) preserving rule-learning & KPIs."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

import typer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from savingstracker.accounts.models import Account
from savingstracker.accounts.service import (
    create_account,
    find_account_by_iban,
    get_account_balance,
    list_user_accounts,
)
from savingstracker.classification.models import Category
from savingstracker.classification.service import (
    IBAN_RE,
    normalize_iban,
    reclassify_user_transactions,
    seed_default_categories,
)
from savingstracker.cli import JsonOption, emit, fail
from savingstracker.core.database import open_cli_session
from savingstracker.insights.service import (
    BudgetError,
    budget_statuses,
    delete_budget,
    detect_recurring_payments,
    net_worth_history,
    set_budget,
    snapshot_user_accounts,
)
from savingstracker.kpis.engine import kpi_engine
from savingstracker.kpis.models import KPIDefinition, KPISnapshot
from savingstracker.kpis.service import (
    ensure_builtin_kpis_seeded,
    evaluate_and_save_kpis_for_user,
    month_bounds,
)
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_transaction
from savingstracker.users.models import User

app = typer.Typer(no_args_is_help=True)
tx_app = typer.Typer(
    help="Classify, exclude, reclassify, and add transactions (with rule learning).",
    no_args_is_help=True,
)
account_app = typer.Typer(
    help="Manage household/personal and depot account flags.",
    no_args_is_help=True,
)
kpi_app = typer.Typer(
    help="Validate, create, list, and evaluate KPI formulas.",
    no_args_is_help=True,
)
app.add_typer(tx_app, name="tx")
app.add_typer(account_app, name="account")
budget_app = typer.Typer(
    help="Monthly spending limits per expense category.",
    no_args_is_help=True,
)
insights_app = typer.Typer(
    help="Net worth over time and recurring payments (subscriptions).",
    no_args_is_help=True,
)
app.add_typer(kpi_app, name="kpi")
app.add_typer(budget_app, name="budget")
app.add_typer(insights_app, name="insights")


async def _get_or_create_household(session: AsyncSession) -> User:
    user = (
        await session.execute(
            select(User).where(User.is_active.is_(True)).order_by(User.created_at.asc())
        )
    ).scalars().first()
    if user is None:
        user = User(name="Household")
        session.add(user)
        await session.flush()
    return user


async def _find_account(
    session: AsyncSession, user_id: uuid.UUID, identifier: str
) -> Account | None:
    raw = identifier.strip()
    try:
        acc_uuid = uuid.UUID(raw)
        acc = (
            await session.execute(
                select(Account).where(Account.id == acc_uuid, Account.user_id == user_id)
            )
        ).scalar_one_or_none()
        if acc is not None:
            return acc
    except ValueError:
        pass
    by_iban = await find_account_by_iban(session, raw, user_id=user_id)
    if by_iban is not None:
        return by_iban
    accounts = await list_user_accounts(session, user_id, only_active=False)
    lowered = raw.lower()
    return next((a for a in accounts if a.name.lower() == lowered), None)


def _parse_month(raw: str | None, json_out: bool) -> tuple[date, date]:
    if not raw:
        return month_bounds()
    try:
        parts = raw.strip().split("-")
        if len(parts) != 2:
            raise ValueError("expected YYYY-MM")
        year, month = int(parts[0]), int(parts[1])
        return month_bounds(date(year, month, 1))
    except ValueError as exc:
        raise fail(f"--month: expected YYYY-MM, got {raw!r}", as_json=json_out, code=2) from exc


# ── tx commands ────────────────────────────────────────────────────────────


@tx_app.command("categories")
def tx_categories(json_out: JsonOption = False) -> None:
    """List available categories (seeding defaults if needed)."""

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            await seed_default_categories(session)
            rows = (
                await session.execute(
                    select(Category).order_by(Category.direction, Category.sort_order, Category.name)
                )
            ).scalars().all()
            return [
                {
                    "id": str(c.id),
                    "name": c.name,
                    "icon": c.icon,
                    "direction": c.direction,
                    "sort_order": c.sort_order,
                }
                for c in rows
            ]

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    text = "\n".join(f"{c['icon']} {c['name']} ({c['direction']})" for c in items)
    emit(items, as_json=json_out, text=text or "no categories")


@tx_app.command("classify")
def tx_classify(
    tx_id: Annotated[str, typer.Argument(help="Transaction UUID.")],
    category_name: Annotated[str, typer.Argument(help="Category name (case-insensitive).")],
    json_out: JsonOption = False,
) -> None:
    """Manually categorize a transaction, learn a household rule, and reclassify siblings."""
    try:
        parsed_id = uuid.UUID(tx_id.strip())
    except ValueError as exc:
        raise fail(f"Invalid transaction UUID: {tx_id!r}", as_json=json_out, code=2) from exc

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            await seed_default_categories(session)
            tx = (
                await session.execute(
                    select(Transaction)
                    .options(selectinload(Transaction.account), selectinload(Transaction.category))
                    .where(Transaction.id == parsed_id)
                )
            ).scalar_one_or_none()
            if tx is None or tx.account is None:
                raise LookupError(f"Transaction not found: {parsed_id}")

            cat = (
                await session.execute(
                    select(Category)
                    .where(func.lower(Category.name) == category_name.strip().lower())
                    .limit(1)
                )
            ).scalars().first()
            if cat is None:
                raise LookupError(f"Category not found: {category_name!r}")

            tx.category_id = cat.id
            tx.is_manually_classified = True
            tx.category = cat
            await session.flush()

            reclassified = await reclassify_user_transactions(session, tx.account.user_id)
            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(
                session, tx.account.user_id, p_start, p_end
            )
            return {
                "transaction_id": str(tx.id),
                "category_id": str(cat.id),
                "category_name": cat.name,
                "category_direction": cat.direction,
                "reclassified": reclassified,
                "kpis_updated": len(snaps),
            }

    try:
        result = asyncio.run(_run())
    except LookupError as exc:
        raise fail(str(exc), as_json=json_out) from exc
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    text = (
        f"Classified {result['transaction_id']} as {result['category_name']} "
        f"(reclassified {result['reclassified']} sibling booking(s))"
    )
    emit(result, as_json=json_out, text=text)


@tx_app.command("exclude")
def tx_exclude(
    tx_id: Annotated[str, typer.Argument(help="Transaction UUID.")],
    include: Annotated[
        bool,
        typer.Option("--include", help="Include the transaction back in household totals."),
    ] = False,
    json_out: JsonOption = False,
) -> None:
    """Exclude (or re-include) a one-off transaction from household cashflow totals."""
    try:
        parsed_id = uuid.UUID(tx_id.strip())
    except ValueError as exc:
        raise fail(f"Invalid transaction UUID: {tx_id!r}", as_json=json_out, code=2) from exc

    exclude_flag = not include

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            tx = (
                await session.execute(
                    select(Transaction)
                    .options(selectinload(Transaction.account))
                    .where(Transaction.id == parsed_id)
                )
            ).scalar_one_or_none()
            if tx is None or tx.account is None:
                raise LookupError(f"Transaction not found: {parsed_id}")

            tx.exclude_from_totals = exclude_flag
            await session.flush()
            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(
                session, tx.account.user_id, p_start, p_end
            )
            return {
                "transaction_id": str(tx.id),
                "exclude_from_totals": bool(tx.exclude_from_totals),
                "kpis_updated": len(snaps),
            }

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    verb = "Excluded" if exclude_flag else "Included"
    emit(result, as_json=json_out, text=f"{verb} {result['transaction_id']} in totals")


@tx_app.command("reclassify")
def tx_reclassify(json_out: JsonOption = False) -> None:
    """Learn household rules from manual labels, reclassify transactions, and refresh KPIs."""

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            await seed_default_categories(session)
            updated = await reclassify_user_transactions(session, user.id)
            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            return {"updated": updated, "kpis_updated": len(snaps)}

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    emit(
        result,
        as_json=json_out,
        text=f"Reclassified {result['updated']} transaction(s); updated {result['kpis_updated']} KPI(s)",
    )


@tx_app.command("add")
def tx_add(
    account: Annotated[str, typer.Option("--account", help="Account UUID, IBAN, or exact name.")],
    tx_date: Annotated[str, typer.Option("--date", help="Transaction date (YYYY-MM-DD).")],
    amount: Annotated[str, typer.Option("--amount", help="Signed amount (positive=income, negative=expense).")],
    description: Annotated[str, typer.Option("--description", help="Transaction description.")],
    counterparty: Annotated[str, typer.Option("--counterparty", help="Counterparty name.")] = "",
    reference: Annotated[str, typer.Option("--reference", help="Reference string.")] = "",
    category: Annotated[str | None, typer.Option("--category", help="Optional category name.")] = None,
    json_out: JsonOption = False,
) -> None:
    """Add a manual/offline transaction, auto-classify, and refresh KPIs."""
    try:
        parsed_date = date.fromisoformat(tx_date.strip())
    except ValueError as exc:
        raise fail(f"--date: expected YYYY-MM-DD, got {tx_date!r}", as_json=json_out, code=2) from exc
    try:
        parsed_amount = Decimal(amount.strip())
    except InvalidOperation as exc:
        raise fail(f"--amount: invalid decimal {amount!r}", as_json=json_out, code=2) from exc

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            await seed_default_categories(session)
            acc = await _find_account(session, user.id, account)
            if acc is None:
                raise LookupError(f"Account not found: {account!r}")

            cat_id: uuid.UUID | None = None
            cat_name: str | None = None
            if category:
                cat = (
                    await session.execute(
                        select(Category)
                        .where(func.lower(Category.name) == category.strip().lower())
                        .limit(1)
                    )
                ).scalars().first()
                if cat is None:
                    raise LookupError(f"Category not found: {category!r}")
                cat_id = cat.id
                cat_name = cat.name

            tx = await add_transaction(
                session,
                user_id=user.id,
                account_id=acc.id,
                tx_date=parsed_date,
                amount=parsed_amount,
                description=description,
                counterparty=counterparty,
                reference=reference,
                category_id=cat_id,
                auto_classify=cat_id is None,
            )
            if cat_name is None and tx.category_id is not None:
                resolved = await session.get(Category, tx.category_id)
                cat_name = resolved.name if resolved else None
            p_start, p_end = month_bounds(parsed_date)
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            return {
                "id": str(tx.id),
                "account_id": str(acc.id),
                "account_name": acc.name,
                "transaction_date": tx.transaction_date.isoformat(),
                "amount": float(tx.amount),
                "description": tx.description,
                "category_name": cat_name or "Uncategorized",
                "kpis_updated": len(snaps),
            }

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    emit(
        result,
        as_json=json_out,
        text=f"Added transaction {result['id']} ({result['amount']:+.2f} -> {result['category_name']})",
    )


# ── account commands ───────────────────────────────────────────────────────


@account_app.command("list")
def account_list(json_out: JsonOption = False) -> None:
    """List active accounts with live balances and household/depot flags."""

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            accounts = await list_user_accounts(session, user.id, only_active=True)
            out: list[dict[str, Any]] = []
            for acc in accounts:
                bal = await get_account_balance(session, acc.id)
                out.append(
                    {
                        "id": str(acc.id),
                        "name": acc.name,
                        "iban": acc.iban,
                        "currency": acc.currency,
                        "balance": float(bal),
                        "include_in_household": bool(acc.include_in_household),
                        "is_depot": bool(acc.is_depot),
                    }
                )
            return out

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    lines = [
        f"{a['name']} [{('depot,' if a['is_depot'] else '')}{'household' if a['include_in_household'] else 'personal'}] "
        f"{a['balance']:.2f} {a['currency']} ({a['id']})"
        for a in items
    ]
    emit(items, as_json=json_out, text="\n".join(lines) or "no active accounts")


@account_app.command("set")
def account_set(
    identifier: Annotated[str, typer.Argument(help="Account UUID, IBAN, or exact name.")],
    household: Annotated[
        bool | None,
        typer.Option("--household/--personal", help="Include in household totals or mark as personal."),
    ] = None,
    depot: Annotated[
        bool | None,
        typer.Option("--depot/--no-depot", help="Mark or unmark account as a securities depot."),
    ] = None,
    name: Annotated[str | None, typer.Option("--name", help="Optional new display name.")] = None,
    balance: Annotated[
        str | None,
        typer.Option("--balance", help="Set today's balance (e.g. for imported card or cash accounts)."),
    ] = None,
    json_out: JsonOption = False,
) -> None:
    """Update household/personal/depot flags, name or balance; reclassify and refresh KPIs."""
    if household is None and depot is None and name is None and balance is None:
        raise fail(
            "Provide at least one of --household/--personal, --depot/--no-depot, --name or --balance",
            as_json=json_out,
            code=2,
        )
    target_balance: Decimal | None = None
    if balance is not None:
        try:
            target_balance = Decimal(balance.strip().replace(",", "."))
        except InvalidOperation as exc:
            raise fail(f"--balance: invalid decimal {balance!r}", as_json=json_out, code=2) from exc

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            acc = await _find_account(session, user.id, identifier)
            if acc is None:
                raise LookupError(f"Account not found: {identifier!r}")

            if household is not None:
                acc.include_in_household = household
            if depot is not None:
                acc.is_depot = depot
                if depot and household is None:
                    acc.include_in_household = False
            if name is not None and name.strip():
                acc.name = name.strip()
            if target_balance is not None:
                current = await get_account_balance(session, acc.id)
                acc.initial_balance = Decimal(str(acc.initial_balance or 0)) + (
                    target_balance - current
                )
            await session.flush()
            if target_balance is not None:
                await snapshot_user_accounts(session, user.id)

            reclassified = await reclassify_user_transactions(session, user.id)
            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            bal = await get_account_balance(session, acc.id)
            return {
                "id": str(acc.id),
                "name": acc.name,
                "iban": acc.iban,
                "currency": acc.currency,
                "balance": float(bal),
                "include_in_household": bool(acc.include_in_household),
                "is_depot": bool(acc.is_depot),
                "reclassified": reclassified,
                "kpis_updated": len(snaps),
            }

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    role = "household" if result["include_in_household"] else "personal"
    depot_str = " (depot)" if result["is_depot"] else ""
    emit(
        result,
        as_json=json_out,
        text=f"Updated {result['name']}: {role}{depot_str} (reclassified {result['reclassified']})",
    )


@account_app.command("add-depot")
def account_add_depot(
    iban: Annotated[str, typer.Option("--iban", help="German depot IBAN (DE + 20 digits).")],
    name: Annotated[str, typer.Option("--name", help="Depot display name.")] = "DKB Depot",
    json_out: JsonOption = False,
) -> None:
    """Pre-register a depot IBAN so giro-to-depot transfers classify as Depot Transfer."""
    norm = normalize_iban(iban)
    if not IBAN_RE.fullmatch(norm):
        raise fail("Enter a German IBAN (DE followed by 20 digits).", as_json=json_out, code=2)

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            await seed_default_categories(session)
            acc = await find_account_by_iban(session, norm, user_id=user.id)
            display_name = (name or "").strip() or "DKB Depot"
            if acc is not None:
                acc.iban = norm
                acc.is_depot = True
                acc.include_in_household = False
                acc.name = display_name
            else:
                acc = await create_account(
                    session,
                    user_id=user.id,
                    name=display_name,
                    iban=norm,
                    is_depot=True,
                    include_in_household=False,
                )
            await session.flush()
            reclassified = await reclassify_user_transactions(session, user.id)
            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            bal = await get_account_balance(session, acc.id)
            return {
                "id": str(acc.id),
                "name": acc.name,
                "iban": acc.iban,
                "currency": acc.currency,
                "balance": float(bal),
                "include_in_household": bool(acc.include_in_household),
                "is_depot": bool(acc.is_depot),
                "reclassified": reclassified,
                "kpis_updated": len(snaps),
            }

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    emit(
        result,
        as_json=json_out,
        text=f"Saved depot {result['name']} (reclassified {result['reclassified']} transaction(s))",
    )


# ── kpi commands ───────────────────────────────────────────────────────────


@kpi_app.command("validate")
def kpi_validate(
    formula: Annotated[str, typer.Argument(help="KPI formula expression to validate.")],
    json_out: JsonOption = False,
) -> None:
    """Validate a KPI formula with asteval (exit 0 = valid, exit 1 = invalid)."""
    is_valid, errors = kpi_engine.validate_formula(formula)
    variables = kpi_engine.extract_variables(formula) if is_valid else []
    payload = {
        "is_valid": is_valid,
        "variables": variables,
        "errors": errors,
    }
    if is_valid:
        emit(
            payload,
            as_json=json_out,
            text=f"valid (variables: {', '.join(variables) or 'none'})",
        )
        return
    emit(payload, as_json=json_out, text=f"invalid: {'; '.join(errors)}")
    raise typer.Exit(1)


@kpi_app.command("list")
def kpi_list(json_out: JsonOption = False) -> None:
    """List active KPI definitions alongside their latest evaluated value."""

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            await ensure_builtin_kpis_seeded(session)
            defs = (
                await session.execute(
                    select(KPIDefinition)
                    .where(
                        (KPIDefinition.user_id == user.id) | (KPIDefinition.user_id.is_(None)),
                        KPIDefinition.is_active.is_(True),
                    )
                    .order_by(KPIDefinition.name)
                )
            ).scalars().all()
            snaps = (
                await session.execute(
                    select(KPISnapshot)
                    .where(KPISnapshot.user_id == user.id)
                    .order_by(KPISnapshot.period_end.desc(), KPISnapshot.computed_at.desc())
                )
            ).scalars().all()
            latest_by_kpi: dict[uuid.UUID, KPISnapshot] = {}
            for s in snaps:
                latest_by_kpi.setdefault(s.kpi_id, s)

            out: list[dict[str, Any]] = []
            for kd in defs:
                snap = latest_by_kpi.get(kd.id)
                out.append(
                    {
                        "id": str(kd.id),
                        "name": kd.name,
                        "description": kd.description,
                        "formula": kd.formula,
                        "unit": kd.unit,
                        "period": kd.period,
                        "value": float(snap.value) if snap is not None else None,
                        "period_start": snap.period_start.isoformat() if snap else None,
                        "period_end": snap.period_end.isoformat() if snap else None,
                    }
                )
            return out

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    lines = [
        f"{k['name']}: {k['value']:.2f}{k['unit']}" if k["value"] is not None else f"{k['name']}: (not evaluated)"
        for k in items
    ]
    emit(items, as_json=json_out, text="\n".join(lines) or "no KPIs")


@kpi_app.command("add")
def kpi_add(
    name: Annotated[str, typer.Option("--name", help="KPI display name.")],
    formula: Annotated[str, typer.Option("--formula", help="KPI formula (e.g. pct(net_cashflow, total_income)).")],
    unit: Annotated[str, typer.Option("--unit", help="Unit string (%, €, ratio).")] = "%",
    description: Annotated[str, typer.Option("--description", help="Short description.")] = "",
    json_out: JsonOption = False,
) -> None:
    """Create a custom KPI formula and immediately evaluate it for the current month."""
    is_valid, errors = kpi_engine.validate_formula(formula)
    if not is_valid:
        raise fail(f"Invalid formula: {'; '.join(errors)}", as_json=json_out)
    variables = kpi_engine.extract_variables(formula)

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            kpi = KPIDefinition(
                user_id=user.id,
                name=name.strip(),
                description=description.strip(),
                formula=formula.strip(),
                unit=unit.strip() or "%",
                period="monthly",
                required_variables={"variables": variables},
                is_active=True,
            )
            session.add(kpi)
            await session.flush()

            p_start, p_end = month_bounds()
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            snap = next((s for s in snaps if s.kpi_id == kpi.id), None)
            return {
                "id": str(kpi.id),
                "name": kpi.name,
                "formula": kpi.formula,
                "unit": kpi.unit,
                "description": kpi.description,
                "value": float(snap.value) if snap is not None else None,
                "period_start": p_start.isoformat(),
                "period_end": p_end.isoformat(),
            }

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    emit(
        result,
        as_json=json_out,
        text=f"Created KPI {result['name']} = {result['value']:.2f}{result['unit']}",
    )


@kpi_app.command("eval")
def kpi_eval(
    month: Annotated[
        str | None,
        typer.Option("--month", help="Target month (YYYY-MM; default: current month)."),
    ] = None,
    json_out: JsonOption = False,
) -> None:
    """Evaluate all active KPIs for a month and upsert snapshots in ``kpi_snapshots``."""
    p_start, p_end = _parse_month(month, json_out)

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            snaps = await evaluate_and_save_kpis_for_user(session, user.id, p_start, p_end)
            return [
                {
                    "kpi_id": str(s.kpi_id),
                    "name": s.kpi_definition.name,
                    "unit": s.kpi_definition.unit,
                    "value": float(s.value),
                    "period_start": s.period_start.isoformat(),
                    "period_end": s.period_end.isoformat(),
                }
                for s in snaps
            ]

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc

    lines = [f"{k['name']}: {k['value']:.2f}{k['unit']}" for k in items]
    emit(items, as_json=json_out, text="\n".join(lines) or "no KPIs evaluated")


# ── tx import ──────────────────────────────────────────────────────────────


@tx_app.command("import")
def tx_import(
    path: Annotated[
        str, typer.Argument(help="CSV export, CAMT .xml, or .zip of CAMT files ('-' reads stdin).")
    ],
    account: Annotated[
        str | None,
        typer.Option("--account", help="Account UUID, IBAN, or exact name to import into."),
    ] = None,
    new_account: Annotated[
        str | None,
        typer.Option("--new-account", help="Create an account with this name for the bookings."),
    ] = None,
    iban: Annotated[
        str | None, typer.Option("--iban", help="IBAN for the new account (optional).")
    ] = None,
    personal: Annotated[
        bool, typer.Option("--personal", help="New account: keep it out of household totals.")
    ] = False,
    invert_sign: Annotated[
        bool | None,
        typer.Option(
            "--invert-sign/--keep-sign",
            help="Flip signs (card statements that list charges as positive). Auto-detected for Amex.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only parse and report; store nothing.")
    ] = False,
    json_out: JsonOption = False,
) -> None:
    """Import bookings from a bank's CSV or CAMT export (for banks without FinTS)."""
    import sys
    from pathlib import Path

    from savingstracker.transactions.importers import (
        ImportFileError,
        import_statement,
        parse_statement,
    )

    try:
        if path == "-":
            data, filename = sys.stdin.buffer.read(), ""
        else:
            file = Path(path).expanduser()
            data, filename = file.read_bytes(), file.name
        parsed = parse_statement(data, filename, invert_sign=invert_sign)
    except (OSError, ImportFileError) as exc:
        raise fail(str(exc), as_json=json_out, code=2 if isinstance(exc, OSError) else 1) from exc

    if dry_run:
        result: dict[str, Any] = {
            "dry_run": True,
            "source": parsed.source,
            "account_iban": parsed.account_iban,
            "currency": parsed.currency,
            "rows": len(parsed.transactions),
            "skipped": parsed.skipped,
            "first_date": parsed.first_date.isoformat() if parsed.first_date else None,
            "last_date": parsed.last_date.isoformat() if parsed.last_date else None,
            "closing_balance": float(parsed.closing_balance)
            if parsed.closing_balance is not None
            else None,
            "warnings": parsed.warnings,
        }
        emit(
            result,
            as_json=json_out,
            text=f"{parsed.source}: {result['rows']} bookings "
            f"({result['first_date']} to {result['last_date']}), {parsed.skipped} skipped",
        )
        return

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            acc = None
            if account:
                acc = await _find_account(session, user.id, account)
                if acc is None:
                    raise LookupError(f"Account not found: {account!r}")
            res = await import_statement(
                session,
                user.id,
                parsed,
                account=acc,
                new_account_name=new_account,
                new_account_iban=iban,
                include_in_household=False if personal else None,
            )
            return res.to_dict()

    try:
        out = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    emit(
        out,
        as_json=json_out,
        text=(
            f"{out['account_name']}: {out['new_transactions']} new, {out['duplicates']} already "
            f"imported, {out['skipped']} skipped ({out['source']})"
            + "".join(f"\nnote: {w}" for w in out["warnings"])
        ),
    )


# ── budget commands ────────────────────────────────────────────────────────


@budget_app.command("list")
def budget_list(
    month: Annotated[str | None, typer.Option("--month", help="YYYY-MM (default: this month).")] = None,
    json_out: JsonOption = False,
) -> None:
    """Budgets with this month's spending and status (ok / warning at 80% / over)."""
    start, _end = _parse_month(month, json_out)

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            return [b.to_dict() for b in await budget_statuses(session, user.id, start)]

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    lines = [
        f"{b['icon']} {b['category_name']}: {b['spent']:.2f} / {b['monthly_limit']:.2f} "
        f"({b['pct']:.0f}%, {b['status']})"
        for b in items
    ]
    emit(items, as_json=json_out, text="\n".join(lines) or "no budgets")


@budget_app.command("set")
def budget_set(
    category: Annotated[str, typer.Argument(help="Expense category name, e.g. Groceries.")],
    monthly_limit: Annotated[str, typer.Argument(help="Monthly limit, e.g. 400.")],
    json_out: JsonOption = False,
) -> None:
    """Create or change a monthly budget for an expense category."""

    async def _run() -> dict[str, Any]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            await seed_default_categories(session)
            budget = await set_budget(session, user.id, category, monthly_limit.replace(",", "."))
            status = next(
                b for b in await budget_statuses(session, user.id) if b.id == budget.id
            )
            return status.to_dict()

    try:
        out = asyncio.run(_run())
    except BudgetError as exc:
        raise fail(str(exc), as_json=json_out, code=2) from exc
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    emit(
        out,
        as_json=json_out,
        text=f"Budget {out['category_name']}: {out['monthly_limit']:.2f} a month "
        f"({out['spent']:.2f} spent this month)",
    )


@budget_app.command("remove")
def budget_remove(
    category: Annotated[str, typer.Argument(help="Category name, category id or budget id.")],
    json_out: JsonOption = False,
) -> None:
    """Delete a budget."""

    async def _run() -> bool:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            return await delete_budget(session, user.id, category)

    try:
        removed = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    if not removed:
        raise fail(f"No budget for {category!r}", as_json=json_out)
    emit({"removed": True, "category": category}, as_json=json_out, text=f"Removed budget {category}")


# ── insights commands ──────────────────────────────────────────────────────


@insights_app.command("networth")
def insights_networth(
    months: Annotated[int, typer.Option("--months", help="Number of month-end points (1-120).")] = 12,
    json_out: JsonOption = False,
) -> None:
    """Net worth (cash + depot securities) at each month end; the last point is today."""

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            return [p.to_dict() for p in await net_worth_history(session, user.id, months)]

    try:
        points = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    lines = [
        f"{p['date']}: {p['total']:.2f} (cash {p['cash']:.2f}, securities {p['securities']:.2f})"
        for p in points
    ]
    emit(points, as_json=json_out, text="\n".join(lines) or "no accounts")


@insights_app.command("subscriptions")
def insights_subscriptions(json_out: JsonOption = False) -> None:
    """Recurring payments found in the last ~13 months, with new ones and price changes."""

    async def _run() -> list[dict[str, Any]]:
        async with open_cli_session() as session:
            user = await _get_or_create_household(session)
            return [p.to_dict() for p in await detect_recurring_payments(session, user.id)]

    try:
        items = asyncio.run(_run())
    except Exception as exc:
        raise fail(str(exc), as_json=json_out) from exc
    total = sum(i["monthly_cost"] for i in items)
    lines = [
        f"{i['name']}: {i['amount']:.2f} {i['cadence']} (~{i['monthly_cost']:.2f}/month)"
        + (" NEW" if i["is_new"] else "")
        + (f" price {i['previous_amount']:.2f} -> {i['amount']:.2f}" if i["previous_amount"] else "")
        for i in items
    ]
    lines.append(f"total ~{total:.2f} a month")
    emit(items, as_json=json_out, text="\n".join(lines))

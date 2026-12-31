"""FastAPI routes for net worth, recurring payments and category budgets."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.auth.dependencies import CurrentUser
from savingstracker.classification.models import Category
from savingstracker.classification.service import seed_default_categories
from savingstracker.core.dependencies import get_db
from savingstracker.insights.models import Budget
from savingstracker.insights.service import (
    BudgetError,
    budget_statuses,
    detect_recurring_payments,
    net_worth_history,
    set_budget,
)

router = APIRouter(tags=["insights"])


@router.get("/insights/net-worth")
async def api_net_worth(
    user: CurrentUser,
    months: int = Query(12, ge=1, le=120),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Net worth (cash + depot securities) at each month end; the last point is today."""
    return [p.to_dict() for p in await net_worth_history(db, user.id, months)]


@router.get("/insights/subscriptions")
async def api_subscriptions(
    user: CurrentUser, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Recurring payments in the last ~13 months, flagged when new or more expensive."""
    items = await detect_recurring_payments(db, user.id)
    return {
        "items": [i.to_dict() for i in items],
        "monthly_total": float(sum((i.monthly_cost for i in items), 0)),
    }


class BudgetUpsert(BaseModel):
    category: str = Field(..., description="Expense category id or name")
    monthly_limit: float = Field(..., gt=0)


def _parse_month(month: str | None) -> date | None:
    if not month:
        return None
    try:
        year, mon = (int(x) for x in month.split("-", 1))
        return date(year, mon, 1)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "month must be YYYY-MM") from exc


@router.get("/budgets")
async def api_list_budgets(
    user: CurrentUser,
    month: str | None = Query(None, description="YYYY-MM (default: this month)"),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    return [b.to_dict() for b in await budget_statuses(db, user.id, _parse_month(month))]


@router.get("/budgets/categories")
async def api_budget_categories(
    user: CurrentUser, db: AsyncSession = Depends(get_db)
) -> list[dict[str, Any]]:
    """Expense categories a budget can be set for."""
    await seed_default_categories(db)
    cats = (
        (
            await db.execute(
                select(Category)
                .where(Category.direction == "expense")
                .order_by(Category.sort_order, Category.name)
            )
        )
        .scalars()
        .all()
    )
    return [{"id": str(c.id), "name": c.name, "icon": c.icon} for c in cats]


@router.put("/budgets")
async def api_set_budget(
    data: BudgetUpsert, user: CurrentUser, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        budget = await set_budget(db, user.id, data.category, data.monthly_limit)
    except BudgetError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    current = next(b for b in await budget_statuses(db, user.id) if b.id == budget.id)
    return current.to_dict()


@router.delete("/budgets/{budget_id}", status_code=status.HTTP_204_NO_CONTENT)
async def api_delete_budget(
    budget_id: uuid.UUID, user: CurrentUser, db: AsyncSession = Depends(get_db)
) -> None:
    budget = (
        await db.execute(select(Budget).where(Budget.id == budget_id, Budget.user_id == user.id))
    ).scalar_one_or_none()
    if budget is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Budget not found")
    await db.delete(budget)
    await db.flush()

"""Budgets: an amount for a spending category from one month until the next budget of it.

What is carried is worked out from the entries, never stored: with carry-over on, each month of
the budget's holding period adds its amount and takes off what was spent, so money not spent
in a month is there for the next one (and an overspend takes off the next).
"""

from datetime import date, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import MoneyBudget, MoneyCategory, MoneyEntry, MoneyLedger
from app.money.amounts import MAX_MINOR
from app.money.categories import check_open
from app.money.entries import MONTH, month_span

router = APIRouter(prefix="/api")

NOT_SPENDING = "Pick an open spending category of this ledger."
NEAR = 4  # Over 80 per cent is a warning: spent * 5 > available * 4.


class BudgetIn(BaseModel):
    category: UUID
    month: str = Field(pattern=MONTH)
    amount: int = Field(ge=0, le=MAX_MINOR)
    carry_over: bool = False


class BudgetOut(BaseModel):
    id: UUID
    category_id: UUID
    month: str
    amount: int
    carry_over: bool


class BudgetRow(BaseModel):
    category_id: UUID
    title: str
    colour: str
    archived: bool
    # None when no budget holds in the month.
    budget: int | None
    carried: int
    spent: int
    # budget + carried - spent, or None when no budget holds.
    left: int | None
    # Over 80 per cent of what is available, and over all of it.
    near: bool
    over: bool
    # The budget in force, its carry-over and the month it was set for; all None without one.
    budget_id: UUID | None
    carry_over: bool | None
    from_month: str | None = Field(alias="from")


class BudgetMonth(BaseModel):
    month: str
    rows: list[BudgetRow]


def months_between(first: date, later: date) -> int:
    return (later.year - first.year) * 12 + later.month - first.month


async def spent_between(session: AsyncSession, category_id: UUID, start: date, end: date) -> int:
    """What was spent in a category from `start` up to `end`, both days included."""
    total = await session.scalar(
        select(func.coalesce(func.sum(MoneyEntry.amount), 0)).where(
            MoneyEntry.category_id == category_id,
            MoneyEntry.kind == "spending",
            MoneyEntry.day >= start,
            MoneyEntry.day <= end,
        )
    )
    return int(total or 0)


async def effective(
    session: AsyncSession, ledger_id: UUID, category_id: UUID, month: date
) -> MoneyBudget | None:
    """The budget that holds in a month: the last one set for the month or before it."""
    return await session.scalar(
        select(MoneyBudget)
        .where(
            MoneyBudget.ledger_id == ledger_id,
            MoneyBudget.category_id == category_id,
            MoneyBudget.month <= month,
        )
        .order_by(MoneyBudget.month.desc())
        .limit(1)
    )


async def row_for(
    session: AsyncSession, ledger_id: UUID, category: MoneyCategory, month: date
) -> BudgetRow:
    budget = await effective(session, ledger_id, category.id, month)
    last = month_span(f"{month:%Y-%m}")[1]
    spent = await spent_between(session, category.id, month, last)
    if budget is None:
        return BudgetRow(
            category_id=category.id,
            title=category.title,
            colour=category.colour,
            archived=category.archived_at is not None,
            budget=None,
            carried=0,
            spent=spent,
            left=None,
            near=False,
            over=False,
            budget_id=None,
            carry_over=None,
            **{"from": None},
        )
    carried = 0
    if budget.carry_over:
        earlier = await spent_between(session, category.id, budget.month, month - timedelta(days=1))
        carried = months_between(budget.month, month) * budget.amount - earlier
    available = budget.amount + carried
    return BudgetRow(
        category_id=category.id,
        title=category.title,
        colour=category.colour,
        archived=category.archived_at is not None,
        budget=budget.amount,
        carried=carried,
        spent=spent,
        left=available - spent,
        near=spent * 5 > available * NEAR,
        over=spent > available,
        budget_id=budget.id,
        carry_over=budget.carry_over,
        **{"from": f"{budget.month:%Y-%m}"},
    )


@router.get("/ledgers/{ledger_id}/budgets")
async def month_budgets(
    ledger_id: UUID,
    user: CurrentUser,
    session: Session,
    month: str = Query(pattern=MONTH),
) -> BudgetMonth:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    categories = await session.scalars(
        select(MoneyCategory)
        .where(MoneyCategory.ledger_id == ledger.id, MoneyCategory.kind == "spending")
        .order_by(MoneyCategory.position, MoneyCategory.id)
    )
    first = date.fromisoformat(f"{month}-01")
    rows = [await row_for(session, ledger.id, category, first) for category in categories]
    return BudgetMonth(month=month, rows=rows)


@router.post("/ledgers/{ledger_id}/budgets")
async def set_budget(
    ledger_id: UUID, body: BudgetIn, user: CurrentUser, session: Session
) -> BudgetOut:
    """Sets the budget of a category from a month. A budget already set for that month changes."""
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    check_open(ledger)
    category = await session.scalar(
        select(MoneyCategory).where(
            MoneyCategory.id == body.category,
            MoneyCategory.ledger_id == ledger.id,
            MoneyCategory.kind == "spending",
            MoneyCategory.archived_at.is_(None),
        )
    )
    if category is None:
        raise HTTPException(422, NOT_SPENDING)
    month = date.fromisoformat(f"{body.month}-01")
    budget = await session.scalar(
        select(MoneyBudget).where(
            MoneyBudget.ledger_id == ledger.id,
            MoneyBudget.category_id == category.id,
            MoneyBudget.month == month,
        )
    )
    if budget is None:
        budget = MoneyBudget(id=uuid4(), ledger_id=ledger.id, category_id=category.id, month=month)
        session.add(budget)
    budget.amount = body.amount
    budget.carry_over = body.carry_over
    await session.commit()
    return BudgetOut(
        id=budget.id,
        category_id=category.id,
        month=body.month,
        amount=budget.amount,
        carry_over=budget.carry_over,
    )


@router.delete("/budgets/{budget_id}", status_code=204)
async def remove_budget(budget_id: UUID, user: CurrentUser, session: Session) -> None:
    budget, ledger, _ = await find(session, MoneyBudget, budget_id, user.id, "member", lock=True)
    check_open(ledger)
    await session.delete(budget)
    await session.commit()

"""Categories: where money goes, spending or income, named once in a ledger whatever the case.

A category in use is never lost: it is archived, or its entries and rules move to another
category of the same kind first. Every write to a ledger goes through `check_open`.
"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import Colour, Title
from app.models import MoneyCategory, MoneyEntry, MoneyLedger, MoneyRepeat
from app.order import end_of, place

router = APIRouter(prefix="/api")

ARCHIVED = "This ledger is archived. Restore it first."
TAKEN = "A category with that name already exists in this ledger."
IN_USE = "It has entries or rules. Archive it, or merge it into another category first."
OTHER_KIND = "Pick a category of the same kind, in this ledger and not archived."
SAME = "Pick another category."


class NewCategory(BaseModel):
    title: Title
    colour: Colour
    kind: Literal["spending", "income"]


class CategoryChange(BaseModel):
    title: Title | None = None
    colour: Colour | None = None
    archived: bool | None = None


class Merge(BaseModel):
    into: UUID


class Place(BaseModel):
    before: UUID | None = None


class CategoryOut(BaseModel):
    id: UUID
    title: str
    colour: str
    kind: str
    archived: bool


def out(category: MoneyCategory) -> CategoryOut:
    return CategoryOut(
        id=category.id,
        title=category.title,
        colour=category.colour,
        kind=category.kind,
        archived=category.archived_at is not None,
    )


async def categories_of(session: AsyncSession, ledger_id: UUID) -> list[CategoryOut]:
    found = await session.scalars(
        select(MoneyCategory)
        .where(MoneyCategory.ledger_id == ledger_id)
        .order_by(MoneyCategory.position, MoneyCategory.id)
    )
    return [out(category) for category in found]


def check_open(ledger: MoneyLedger) -> None:
    """Call for every write to a ledger. An archived ledger is read only."""
    if ledger.archived_at is not None:
        raise HTTPException(409, ARCHIVED)


async def check_title(
    session: AsyncSession, ledger_id: UUID, title: str, but: UUID | None = None
) -> None:
    """Titles are unique in a ledger whatever their case, archived ones included."""
    clash = select(MoneyCategory.id).where(
        MoneyCategory.ledger_id == ledger_id,
        func.lower(MoneyCategory.title) == func.lower(title),
    )
    if but is not None:
        clash = clash.where(MoneyCategory.id != but)
    if await session.scalar(clash.limit(1)) is not None:
        raise HTTPException(409, TAKEN)


async def in_use(session: AsyncSession, category_id: UUID) -> bool:
    return bool(
        await session.scalar(
            select(
                or_(
                    exists().where(MoneyEntry.category_id == category_id),
                    exists().where(MoneyRepeat.category_id == category_id),
                )
            )
        )
    )


@router.post("/ledgers/{ledger_id}/categories", status_code=201)
async def add_category(
    ledger_id: UUID, body: NewCategory, user: CurrentUser, session: Session
) -> CategoryOut:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    check_open(ledger)
    await check_title(session, ledger_id, body.title)
    category = MoneyCategory(
        id=uuid4(),
        ledger_id=ledger_id,
        title=body.title,
        colour=body.colour,
        kind=body.kind,
        position=await end_of(session, MoneyCategory, MoneyCategory.ledger_id == ledger_id),
    )
    session.add(category)
    await session.commit()
    return out(category)


@router.post("/categories/{category_id}")
async def change_category(
    category_id: UUID, body: CategoryChange, user: CurrentUser, session: Session
) -> CategoryOut:
    category, ledger, _ = await find(
        session, MoneyCategory, category_id, user.id, "member", lock=True
    )
    check_open(ledger)
    if body.title is not None:
        await check_title(session, ledger.id, body.title, but=category.id)
        category.title = body.title
    if body.colour is not None:
        category.colour = body.colour
    if body.archived is not None:
        if not body.archived:
            category.archived_at = None
        elif category.archived_at is None:
            category.archived_at = datetime.now(UTC)
    await session.commit()
    return out(category)


@router.post("/categories/{category_id}/place", status_code=204)
async def place_category(
    category_id: UUID, body: Place, user: CurrentUser, session: Session
) -> None:
    category, ledger, _ = await find(
        session, MoneyCategory, category_id, user.id, "member", lock=True
    )
    check_open(ledger)
    await place(
        session, MoneyCategory, MoneyCategory.ledger_id == ledger.id, category.id, body.before
    )
    await session.commit()


@router.post("/categories/{category_id}/merge", status_code=204)
async def merge_category(
    category_id: UUID, body: Merge, user: CurrentUser, session: Session
) -> None:
    """Moves the entries and rules of this category to another one of the same kind, then
    removes this category. Budgets of this category go with it."""
    category, ledger, _ = await find(
        session, MoneyCategory, category_id, user.id, "member", lock=True
    )
    check_open(ledger)
    if body.into == category.id:
        raise HTTPException(422, SAME)
    target = await session.scalar(
        select(MoneyCategory).where(
            MoneyCategory.id == body.into,
            MoneyCategory.ledger_id == ledger.id,
            MoneyCategory.kind == category.kind,
            MoneyCategory.archived_at.is_(None),
        )
    )
    if target is None:
        raise HTTPException(422, OTHER_KIND)
    await session.execute(
        update(MoneyEntry)
        .where(MoneyEntry.category_id == category.id)
        .values(category_id=target.id)
    )
    await session.execute(
        update(MoneyRepeat)
        .where(MoneyRepeat.category_id == category.id)
        .values(category_id=target.id)
    )
    await session.delete(category)
    await session.commit()


@router.delete("/categories/{category_id}", status_code=204)
async def delete_category(category_id: UUID, user: CurrentUser, session: Session) -> None:
    category, ledger, _ = await find(
        session, MoneyCategory, category_id, user.id, "member", lock=True
    )
    check_open(ledger)
    if await in_use(session, category.id):
        raise HTTPException(409, IN_USE)
    await session.delete(category)
    await session.commit()

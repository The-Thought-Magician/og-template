"""Ledgers: a book of money in and out, in one currency, held by a team.

Members change a ledger, owners delete it. An archived ledger is read only until it is restored,
and a free team holds as many ledgers as `free_team_ledgers` counts, archived ones left out.
"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings, Settings
from app.db import Session
from app.inputs import Colour, Title
from app.models import MoneyCategory, MoneyEntry, MoneyLedger
from app.money.amounts import decimals_of
from app.money.categories import CategoryOut, categories_of
from app.teams import Role, find_team, is_pro

router = APIRouter(prefix="/api")

CURRENCY = r"^[A-Z]{3}$"
ARCHIVED = "This ledger is archived. Restore it first."
CURRENCY_FIXED = "A ledger's currency cannot change once it has entries."

# Made with each new ledger: title, colour, kind.
DEFAULT_CATEGORIES: list[tuple[str, Colour, Literal["spending", "income"]]] = [
    ("Food", "orange", "spending"),
    ("Home", "blue", "spending"),
    ("Transport", "green", "spending"),
    ("Health", "red", "spending"),
    ("Fun", "pink", "spending"),
    ("Work", "purple", "spending"),
    ("Other", "grey", "spending"),
    ("Income", "yellow", "income"),
]


class NewLedger(BaseModel):
    title: Title
    currency: str = Field(pattern=CURRENCY)


class LedgerChange(BaseModel):
    title: Title | None = None
    currency: str | None = Field(default=None, pattern=CURRENCY)
    archived: bool | None = None


class LedgerSummary(BaseModel):
    id: UUID
    title: str
    currency: str
    decimals: int
    archived: bool


class LedgerOut(LedgerSummary):
    # Once true, the currency is fixed.
    has_entries: bool
    categories: list[CategoryOut]
    team_id: UUID
    # The asking person's role in the ledger's team.
    role: Role


def summary(ledger: MoneyLedger) -> LedgerSummary:
    return LedgerSummary(
        id=ledger.id,
        title=ledger.title,
        currency=ledger.currency,
        decimals=decimals_of(ledger.currency),
        archived=ledger.archived_at is not None,
    )


async def has_entries(session: AsyncSession, ledger_id: UUID) -> bool:
    return bool(await session.scalar(select(exists().where(MoneyEntry.ledger_id == ledger_id))))


async def check_ledger_room(session: AsyncSession, team_id: UUID, settings: Settings) -> None:
    """Call with the team locked."""
    if await is_pro(session, team_id):
        return
    limit = settings.free_team_ledgers
    held = await session.scalar(
        select(func.count()).where(
            MoneyLedger.team_id == team_id, MoneyLedger.archived_at.is_(None)
        )
    )
    if (held or 0) >= limit:
        raise HTTPException(
            409, f"A free team holds {limit} ledgers. Upgrade to Pro, or archive a ledger."
        )


@router.post("/teams/{team_id}/ledgers", status_code=201)
async def create_ledger(
    team_id: UUID, body: NewLedger, user: CurrentUser, session: Session, settings: AppSettings
) -> LedgerSummary:
    await find_team(session, team_id, user.id, "member", lock=True)
    await check_ledger_room(session, team_id, settings)
    ledger = MoneyLedger(
        id=uuid4(), team_id=team_id, title=body.title, currency=body.currency, made_by=user.id
    )
    session.add(ledger)
    # Flushed first: the categories refer to the ledger and the two have no relationship.
    await session.flush()
    for position, (title, colour, kind) in enumerate(DEFAULT_CATEGORIES, 1):
        session.add(
            MoneyCategory(
                id=uuid4(),
                ledger_id=ledger.id,
                title=title,
                colour=colour,
                kind=kind,
                position=position,
            )
        )
    await session.commit()
    return summary(ledger)


@router.get("/teams/{team_id}/ledgers")
async def list_ledgers(team_id: UUID, user: CurrentUser, session: Session) -> list[LedgerSummary]:
    await find_team(session, team_id, user.id, "viewer")
    ledgers = await session.scalars(
        select(MoneyLedger)
        .where(MoneyLedger.team_id == team_id)
        .order_by(MoneyLedger.created_at, MoneyLedger.id)
    )
    return [summary(ledger) for ledger in ledgers]


async def out(session: AsyncSession, ledger: MoneyLedger, role: Role) -> LedgerOut:
    return LedgerOut(
        **summary(ledger).model_dump(),
        has_entries=await has_entries(session, ledger.id),
        categories=await categories_of(session, ledger.id),
        team_id=ledger.team_id,
        role=role,
    )


@router.get("/ledgers/{ledger_id}")
async def show_ledger(ledger_id: UUID, user: CurrentUser, session: Session) -> LedgerOut:
    ledger, _, role = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    return await out(session, ledger, role)


@router.post("/ledgers/{ledger_id}")
async def change_ledger(
    ledger_id: UUID, body: LedgerChange, user: CurrentUser, session: Session, settings: AppSettings
) -> LedgerOut:
    ledger, _, role = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    if body.archived is False and ledger.archived_at is not None:
        await check_ledger_room(session, ledger.team_id, settings)
        ledger.archived_at = None
    if body.archived is True and ledger.archived_at is None:
        ledger.archived_at = datetime.now(UTC)
    if ledger.archived_at is not None and (body.title is not None or body.currency is not None):
        raise HTTPException(409, ARCHIVED)
    if body.title is not None:
        ledger.title = body.title
    if body.currency is not None and body.currency != ledger.currency:
        if await has_entries(session, ledger.id):
            raise HTTPException(409, CURRENCY_FIXED)
        ledger.currency = body.currency
    await session.commit()
    return await out(session, ledger, role)


@router.delete("/ledgers/{ledger_id}", status_code=204)
async def delete_ledger(ledger_id: UUID, user: CurrentUser, session: Session) -> None:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "owner", lock=True)
    await session.delete(ledger)
    await session.commit()

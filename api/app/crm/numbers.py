"""Numbers of a CRM's deals: won and lost by month, the share won, the mean days to win, and the
same by the person who owns each deal. A deal is decided on the day of its last stage move, or on
the day it was made when it never moved."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.pipeline import moves, text_of
from app.crm.scope import NO_PERSON, people_names, table_of
from app.db import Session
from app.models import CrmBook, TableRow

router = APIRouter(prefix="/api")

NO_OWNER = "No owner"


class MonthLine(BaseModel):
    month: str
    won: int
    lost: int
    won_total: str
    lost_total: str


class PersonLine(BaseModel):
    name: str
    won: int
    lost: int


class Numbers(BaseModel):
    months: list[MonthLine]
    share_won: float | None
    mean_days_to_win: float | None
    by_person: list[PersonLine]


@dataclass
class Tally:
    won: int = 0
    lost: int = 0
    won_total: Decimal = Decimal(0)
    lost_total: Decimal = Decimal(0)
    days: list[float] = field(default_factory=list)


@router.get("/crm/{crm_id}/numbers")
async def show_numbers(crm_id: UUID, user: CurrentUser, session: Session) -> Numbers:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    stage_key = crm.roles["deals.stage"]
    won, lost = crm.roles["deals.won"], crm.roles["deals.lost"]
    value_key = crm.roles["deals.value"]
    owner_key = crm.roles["deals.owner"]
    deals = list(
        await session.scalars(select(TableRow).where(TableRow.table_id == table_of(crm, "deals")))
    )
    since = await moves(session, crm)
    by_month: dict[str, Tally] = {}
    by_owner: dict[UUID | None, Tally] = {}
    for deal in deals:
        stage = str(deal.cells.get(stage_key))
        if stage not in (won, lost):
            continue
        outcome = "Won" if stage == won else "Lost"
        decided: datetime = since.get(deal.id, deal.created_at)
        amount = Decimal(str(deal.cells.get(value_key) or 0))
        owner = deal.cells.get(owner_key)
        owner_id = None if owner is None else UUID(str(owner))
        for tally in (
            by_month.setdefault(decided.astimezone(UTC).strftime("%Y-%m"), Tally()),
            by_owner.setdefault(owner_id, Tally()),
        ):
            if outcome == "Won":
                tally.won += 1
                tally.won_total += amount
                tally.days.append((decided - deal.created_at).total_seconds() / 86400)
            else:
                tally.lost += 1
                tally.lost_total += amount
    won = sum(tally.won for tally in by_month.values())
    lost = sum(tally.lost for tally in by_month.values())
    days = [day for tally in by_month.values() for day in tally.days]
    people = await people_names(session, {owner for owner in by_owner if owner is not None})
    return Numbers(
        months=[
            MonthLine(
                month=month,
                won=tally.won,
                lost=tally.lost,
                won_total=text_of(tally.won_total),
                lost_total=text_of(tally.lost_total),
            )
            for month, tally in sorted(by_month.items())
        ],
        share_won=None if won + lost == 0 else won / (won + lost),
        mean_days_to_win=None if not days else round(sum(days) / len(days), 1),
        by_person=[
            PersonLine(
                name=NO_OWNER if owner is None else people.get(owner, NO_PERSON),
                won=tally.won,
                lost=tally.lost,
            )
            for owner, tally in sorted(by_owner.items(), key=lambda item: str(item[0]))
        ],
    )

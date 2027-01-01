"""Numbers of a CRM's deals: won and lost by month, the share won, the mean days to win, and the
same by the person who owns each deal. A deal is decided on the day of its last stage move, or on
the day it was made when it never moved."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.pipeline import deal_rows, text_of
from app.crm.scope import NO_PERSON, people_names
from app.db import Session
from app.models import CrmBook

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


@router.get("/crm/{crm_id}/numbers")
async def show_numbers(crm_id: UUID, user: CurrentUser, session: Session) -> Numbers:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    won, lost = crm.roles["deals.won"], crm.roles["deals.lost"]
    deals = deal_rows(crm)
    decided = [won, lost]
    month = func.to_char(func.timezone("UTC", deals.c.since), "YYYY-MM")
    by_month: dict[str, Tally] = {}
    for found_month, stage, count, total in await session.execute(
        select(month, deals.c.stage, func.count(), func.sum(deals.c.value))
        .where(deals.c.stage.in_(decided))
        .group_by(month, deals.c.stage)
    ):
        tally = by_month.setdefault(found_month, Tally())
        if stage == won:
            tally.won += count
            tally.won_total += total or Decimal(0)
        else:
            tally.lost += count
            tally.lost_total += total or Decimal(0)
    by_owner: dict[UUID | None, Tally] = {}
    for owner, stage, count in await session.execute(
        select(deals.c.owner, deals.c.stage, func.count())
        .where(deals.c.stage.in_(decided))
        .group_by(deals.c.owner, deals.c.stage)
    ):
        tally = by_owner.setdefault(owner, Tally())
        if stage == won:
            tally.won += count
        else:
            tally.lost += count
    mean = await session.scalar(
        select(func.avg(func.extract("epoch", deals.c.since - deals.c.made) / 86400)).where(
            deals.c.stage == won
        )
    )
    total_won = sum(tally.won for tally in by_month.values())
    total_lost = sum(tally.lost for tally in by_month.values())
    people = await people_names(session, {owner for owner in by_owner if owner is not None})
    return Numbers(
        months=[
            MonthLine(
                month=found_month,
                won=tally.won,
                lost=tally.lost,
                won_total=text_of(tally.won_total),
                lost_total=text_of(tally.lost_total),
            )
            for found_month, tally in sorted(by_month.items())
        ],
        share_won=None if total_won + total_lost == 0 else total_won / (total_won + total_lost),
        mean_days_to_win=None if mean is None else round(float(mean), 1),
        by_person=[
            PersonLine(
                name=NO_OWNER if owner is None else people.get(owner, NO_PERSON),
                won=tally.won,
                lost=tally.lost,
            )
            for owner, tally in sorted(by_owner.items(), key=lambda item: str(item[0]))
        ],
    )

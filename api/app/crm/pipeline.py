"""The pipeline of a CRM: the deals of each stage with their count, their value and what they are
expected to bring, and the open deals that have stood too long in their stage."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Numeric, Uuid, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Subquery

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.scope import NO_NAME, names_of, stage_choices, table_of
from app.db import Session
from app.live_changes import BookTeller
from app.models import CrmBook, CrmEntry, TableRow

router = APIRouter(prefix="/api")

NO_STAGE = "Pick a stage of this pipeline."
Chance = Annotated[int, Field(ge=0, le=100)]
StaleDays = Annotated[int, Field(ge=1, le=365)]
# The standing deals listed for each stage; the count of all of them is in stale_count.
STALE_LIST = 50


class StaleDeal(BaseModel):
    id: UUID
    name: str
    days: int


class StageLine(BaseModel):
    id: str
    stage: str
    count: int
    total: str
    expected: str
    stale: list[StaleDeal]
    stale_count: int


class Pipeline(BaseModel):
    stages: list[StageLine]
    chances: dict[str, int]
    stale_days: int


class PipelineSet(BaseModel):
    chances: dict[str, Chance] = Field(default_factory=dict)
    stale_days: StaleDays | None = None


def text_of(amount: Decimal) -> str:
    """A decimal as plain text, without an exponent: 100 is "100", not "1E+2"."""
    return format(amount.normalize(), "f")


def deal_rows(crm: CrmBook) -> Subquery:
    """Each deal of the CRM with its stage id, its value, and its owner. `since` is when it reached
    its stage: its last stage move, or the day it was made when it never moved. Deals without a
    stage or value still appear; the sums leave them out."""
    moved = (
        select(CrmEntry.row_id.label("row_id"), func.max(CrmEntry.at).label("at"))
        .where(CrmEntry.crm_id == crm.id, CrmEntry.kind == "stage")
        .group_by(CrmEntry.row_id)
        .subquery()
    )
    return (
        select(
            TableRow.id.label("id"),
            TableRow.cells[crm.roles["deals.stage"]].astext.label("stage"),
            cast(TableRow.cells[crm.roles["deals.value"]].astext, Numeric).label("value"),
            cast(TableRow.cells[crm.roles["deals.owner"]].astext, Uuid).label("owner"),
            func.coalesce(moved.c.at, TableRow.created_at).label("since"),
            TableRow.created_at.label("made"),
        )
        .select_from(TableRow)
        .outerjoin(moved, moved.c.row_id == TableRow.id)
        .where(TableRow.table_id == table_of(crm, "deals"))
        .subquery("deals")
    )


async def build(session: AsyncSession, crm: CrmBook) -> Pipeline:
    stages = await stage_choices(session, crm.roles)
    won, lost = crm.roles["deals.won"], crm.roles["deals.lost"]
    now = datetime.now(UTC)
    # A deal is stale when it has stood for more than stale_days whole days: its age is at
    # least one more day than that.
    cutoff = now - timedelta(days=crm.stale_days + 1)
    deals = deal_rows(crm)
    found = await session.execute(
        select(
            deals.c.stage,
            func.count(),
            func.sum(deals.c.value),
            func.count().filter(deals.c.since <= cutoff),
        ).group_by(deals.c.stage)
    )
    sums = {row[0]: (row[1], row[2], row[3]) for row in found}
    open_ids = [choice["id"] for choice in stages if choice["id"] not in (won, lost)]
    standing = await stale_deals(session, deals, open_ids, cutoff, now)
    lines: dict[str, StageLine] = {}
    for choice in stages:
        count, total, stale = sums.get(choice["id"], (0, None, 0))
        amount = Decimal(0) if total is None else Decimal(total)
        lines[choice["id"]] = StageLine(
            id=choice["id"],
            stage=choice["name"],
            count=count,
            total=text_of(amount),
            expected=text_of(amount * Decimal(crm.chances.get(choice["id"], 0)) / 100),
            stale=standing.get(choice["id"], []),
            stale_count=stale,
        )
    return Pipeline(
        stages=list(lines.values()),
        chances={stage: crm.chances.get(stage, 0) for stage in lines},
        stale_days=crm.stale_days,
    )


async def stale_deals(
    session: AsyncSession,
    deals: Subquery,
    open_ids: list[str],
    cutoff: datetime,
    now: datetime,
) -> dict[str, list[StaleDeal]]:
    """The longest standing deals of each open stage, at most STALE_LIST of each, oldest first."""
    ranked = (
        select(
            deals.c.id,
            deals.c.stage,
            deals.c.since,
            func.row_number()
            .over(partition_by=deals.c.stage, order_by=(deals.c.since, deals.c.id))
            .label("rank"),
        )
        .where(deals.c.stage.in_(open_ids), deals.c.since <= cutoff)
        .subquery()
    )
    listed = (
        await session.execute(
            select(ranked.c.id, ranked.c.stage, ranked.c.since)
            .where(ranked.c.rank <= STALE_LIST)
            .order_by(ranked.c.stage, ranked.c.rank)
        )
    ).all()
    rows = list(
        await session.scalars(
            select(TableRow).where(TableRow.id.in_([row_id for row_id, _, _ in listed]))
        )
    )
    names = await names_of(session, rows)
    standing: dict[str, list[StaleDeal]] = {}
    for row_id, stage, since in listed:
        item = StaleDeal(id=row_id, name=names.get(row_id, NO_NAME), days=(now - since).days)
        standing.setdefault(stage, []).append(item)
    return standing


@router.get("/crm/{crm_id}/pipeline")
async def show_pipeline(crm_id: UUID, user: CurrentUser, session: Session) -> Pipeline:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    return await build(session, crm)


@router.post("/crm/{crm_id}/pipeline", status_code=204)
async def set_pipeline(
    crm_id: UUID, body: PipelineSet, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "owner", lock=True)
    known = {choice["id"] for choice in await stage_choices(session, crm.roles)}
    if any(stage not in known for stage in body.chances):
        raise HTTPException(422, NO_STAGE)
    crm.chances = {**crm.chances, **body.chances}
    if body.stale_days is not None:
        crm.stale_days = body.stale_days
    await session.commit()
    tell(book.team_id, book.id)

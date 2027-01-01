"""The pipeline of a CRM: the deals of each stage with their count, their value and what they are
expected to bring, and the open deals that have stood too long in their stage."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.sample import OPEN_STAGES, STAGES
from app.crm.scope import NO_NAME, names_of, table_of
from app.db import Session
from app.live_changes import BookTeller
from app.models import CrmBook, CrmEntry, TableColumn, TableRow

router = APIRouter(prefix="/api")

NO_STAGE = "Pick a stage of this pipeline."
Chance = Annotated[int, Field(ge=0, le=100)]
StaleDays = Annotated[int, Field(ge=1, le=365)]


class StaleDeal(BaseModel):
    id: UUID
    name: str
    days: int


class StageLine(BaseModel):
    stage: str
    count: int
    total: str
    expected: str
    stale: list[StaleDeal]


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


async def choice_names(session: AsyncSession, crm: CrmBook) -> dict[str, str]:
    """The names of the stage choices, by their ids."""
    stage = await session.get(TableColumn, UUID(crm.roles["deals.stage"]))
    assert stage is not None
    return {choice["id"]: choice["name"] for choice in stage.options["choices"]}


async def moves(session: AsyncSession, crm: CrmBook) -> dict[UUID, datetime]:
    """When each deal last moved stage."""
    found = await session.execute(
        select(CrmEntry.row_id, func.max(CrmEntry.at))
        .where(CrmEntry.crm_id == crm.id, CrmEntry.kind == "stage")
        .group_by(CrmEntry.row_id)
    )
    return {row_id: at for row_id, at in found.all()}


async def build(session: AsyncSession, crm: CrmBook) -> Pipeline:
    names = await choice_names(session, crm)
    stage_key = crm.roles["deals.stage"]
    value_key = crm.roles["deals.value"]
    deals = list(
        await session.scalars(select(TableRow).where(TableRow.table_id == table_of(crm, "deals")))
    )
    labels = await names_of(session, deals)
    since = await moves(session, crm)
    now = datetime.now(UTC)
    lines = {
        name: StageLine(stage=name, count=0, total="0", expected="0", stale=[]) for name in STAGES
    }
    totals = {name: Decimal(0) for name in STAGES}
    expected = {name: Decimal(0) for name in STAGES}
    for deal in deals:
        stage = names.get(str(deal.cells.get(stage_key)))
        if stage is None:
            continue
        line = lines[stage]
        line.count += 1
        amount = Decimal(str(deal.cells.get(value_key) or 0))
        totals[stage] += amount
        expected[stage] += amount * Decimal(crm.chances.get(stage, 0)) / 100
        if stage in OPEN_STAGES:
            days = (now - since.get(deal.id, deal.created_at)).days
            if days > crm.stale_days:
                line.stale.append(
                    StaleDeal(id=deal.id, name=labels.get(deal.id, NO_NAME), days=days)
                )
    for name, line in lines.items():
        line.total = text_of(totals[name])
        line.expected = text_of(expected[name])
    return Pipeline(
        stages=list(lines.values()),
        chances={name: crm.chances.get(name, 0) for name in STAGES},
        stale_days=crm.stale_days,
    )


@router.get("/crm/{crm_id}/pipeline")
async def show_pipeline(crm_id: UUID, user: CurrentUser, session: Session) -> Pipeline:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    return await build(session, crm)


@router.post("/crm/{crm_id}/pipeline", status_code=204)
async def set_pipeline(
    crm_id: UUID, body: PipelineSet, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "owner", lock=True)
    if any(name not in STAGES for name in body.chances):
        raise HTTPException(422, NO_STAGE)
    crm.chances = {**crm.chances, **body.chances}
    if body.stale_days is not None:
        crm.stale_days = body.stale_days
    await session.commit()
    tell(book.team_id, book.id)

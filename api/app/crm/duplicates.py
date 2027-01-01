"""Likely duplicates among a CRM's people and companies, and joining two rows of one of them.

Nothing is joined by itself: a person picks the two rows, and the value of each cell to keep.
"""

import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.scope import crm_row, names_of, table_of
from app.db import Session
from app.live_changes import BookTeller
from app.models import (
    CrmBook,
    CrmEntry,
    CrmTask,
    RowComment,
    RowFile,
    RowLink,
    TableColumn,
    TableRow,
)
from app.tables.history import record, state_of
from app.tables.kinds import link_columns
from app.tables.shape import RowOut, columns_of, context_for, shape

router = APIRouter(prefix="/api")

GROUP_LIMIT = 100
SAME_ROW = "Pick two different rows."
ONE_TABLE = "Pick two rows of the same table."
NOT_PLAIN = "Pick a column that is not a link, to keep its value."
WHY_EMAIL = "Same email"
WHY_PHONE = "Same phone"
WHY_SITE = "Same website"
WHY_NAME = "Same name at one company"


class Group(BaseModel):
    why: str
    rows: list[RowOut]


class Duplicates(BaseModel):
    groups: list[Group]
    more: int


class Merge(BaseModel):
    keep: UUID
    drop: UUID
    take: dict[UUID, Literal["keep", "drop"]] = Field(default_factory=dict)


def text_of(value: object) -> str:
    return "" if value is None else str(value)


def site_key(text: str) -> str:
    """A website without its scheme, "www." or a final slash, in lower case."""
    bare = re.sub(r"^https?://", "", text.strip().casefold())
    return re.sub(r"/$", "", re.sub(r"^www\.", "", bare))


def keys_of(
    crm: CrmBook, kind: str, row: TableRow, companies: dict[UUID, list[UUID]]
) -> list[tuple[str, str]]:
    """The reasons a row may be a duplicate, each with the key that it matches on."""
    if kind == "companies":
        site = site_key(text_of(row.cells.get(crm.roles["companies.site"])))
        return [(WHY_SITE, site)] if site else []
    found: list[tuple[str, str]] = []
    email = text_of(row.cells.get(crm.roles["people.email"])).strip().casefold()
    if email:
        found.append((WHY_EMAIL, email))
    digits = re.sub(r"\D", "", text_of(row.cells.get(crm.roles["people.phone"])))
    if digits:
        found.append((WHY_PHONE, digits))
    name = text_of(row.cells.get(crm.roles["people.name"])).strip().casefold()
    if name:
        found += [(WHY_NAME, f"{name}|{company}") for company in companies.get(row.id, [])]
    return found


async def companies_of(session: AsyncSession, crm: CrmBook) -> dict[UUID, list[UUID]]:
    """The companies that each person links to."""
    column = await session.get(TableColumn, UUID(crm.roles["people.company"]))
    assert column is not None
    key, mine, other = link_columns(column)
    found: dict[UUID, list[UUID]] = defaultdict(list)
    for person, company in await session.execute(
        select(mine, other).where(RowLink.column_id == key)
    ):
        found[person].append(company)
    return found


async def groups_in(session: AsyncSession, crm: CrmBook, table: str) -> Duplicates:
    """The likely duplicates among the people, or the companies, of a CRM."""
    table_id = table_of(crm, table)
    rows = list(
        await session.scalars(
            select(TableRow)
            .where(TableRow.table_id == table_id)
            .order_by(TableRow.position, TableRow.id)
        )
    )
    companies = await companies_of(session, crm) if table == "people" else {}
    found: dict[tuple[str, str], list[TableRow]] = defaultdict(list)
    for row in rows:
        for reason in keys_of(crm, table, row, companies):
            found[reason].append(row)
    clusters = sorted((key, members) for key, members in found.items() if len(members) > 1)
    columns = await columns_of(session, table_id)
    context = await context_for(session, table_id)
    groups = [
        Group(why=why, rows=await shape(session, context, columns, members))
        for (why, _), members in clusters[:GROUP_LIMIT]
    ]
    return Duplicates(groups=groups, more=max(len(clusters) - GROUP_LIMIT, 0))


@router.get("/crm/{crm_id}/duplicates")
async def duplicates(
    crm_id: UUID,
    user: CurrentUser,
    session: Session,
    table: Literal["people", "companies"] = "people",
) -> Duplicates:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    return await groups_in(session, crm, table)


async def move_links(session: AsyncSession, keep: UUID, drop: UUID) -> None:
    """Every link of the dropped row goes to the kept one. A link the kept row has already is
    kept once, and a link between the two is gone."""
    touching = or_(RowLink.row_id == drop, RowLink.target_id == drop)
    moved = list(await session.scalars(select(RowLink).where(touching)))
    if not moved:
        return
    await session.execute(delete(RowLink).where(touching))
    values = []
    for link in moved:
        row = keep if link.row_id == drop else link.row_id
        target = keep if link.target_id == drop else link.target_id
        if row != target:
            values.append(
                {
                    "column_id": link.column_id,
                    "row_id": row,
                    "target_id": target,
                    "position": link.position,
                }
            )
    if values:
        await session.execute(pg_insert(RowLink).values(values).on_conflict_do_nothing())


@router.post("/crm/{crm_id}/merge", status_code=204)
async def merge(
    crm_id: UUID,
    body: Merge,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> None:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "member", lock=True)
    if body.keep == body.drop:
        raise HTTPException(422, SAME_ROW)
    keep = await crm_row(session, crm, body.keep)
    drop = await crm_row(session, crm, body.drop)
    if keep.table_id != drop.table_id:
        raise HTTPException(422, ONE_TABLE)
    columns = await columns_of(session, keep.table_id)
    plain = {column.id for column in columns if column.kind != "link"}
    if any(key not in plain for key in body.take):
        raise HTTPException(422, NOT_PLAIN)
    context = await context_for(session, keep.table_id)
    before = await state_of(session, context, columns, [keep])
    joined = (await names_of(session, [drop]))[drop.id]
    cells = dict(keep.cells)
    for key, who in body.take.items():
        if who == "keep":
            continue
        if str(key) in drop.cells:
            cells[str(key)] = drop.cells[str(key)]
        else:
            cells.pop(str(key), None)
    keep.cells = cells
    await move_links(session, keep.id, drop.id)
    for model in (RowFile, RowComment, CrmEntry, CrmTask):
        await session.execute(update(model).where(model.row_id == drop.id).values(row_id=keep.id))
    session.add(
        CrmEntry(
            crm_id=crm.id,
            row_id=keep.id,
            kind="joined",
            text=f"Joined with {joined}",
            user_id=user.id,
            at=datetime.now(UTC),
        )
    )
    await session.flush()
    await record(session, context, columns, [keep], before, user.id)
    await session.execute(delete(TableRow).where(TableRow.id == drop.id))
    await session.commit()
    tell(book.team_id, book.id)

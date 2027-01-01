"""The page of one CRM row: its cells with what each column means, the people, companies and deals
it links to with their names, and its open tasks."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.sample import COLUMN_ROLES
from app.crm.scope import NO_NAME, crm_row, link_columns_of, linked, names_of
from app.crm.tasks import TaskOut, shown_tasks
from app.db import Session
from app.models import CrmBook, CrmTask, TableRow
from app.tables.shape import columns_of, context_for, shape

router = APIRouter(prefix="/api")

TABLE_KEYS = ("people", "companies", "deals")


class CellOut(BaseModel):
    column_id: UUID
    title: str
    kind: str
    meaning: str | None
    value: Any


class Linked(BaseModel):
    id: UUID
    name: str
    table: str


class RowPage(BaseModel):
    id: UUID
    table: str
    name: str
    cells: list[CellOut]
    links: list[Linked]
    tasks: list[TaskOut]


def table_key(roles: dict[str, str], table_id: UUID) -> str | None:
    """The role name of a CRM table: people, companies or deals, or None for any other table."""
    return next((key for key in TABLE_KEYS if roles[key] == str(table_id)), None)


@router.get("/crm/{crm_id}/rows/{row_id}")
async def show_row_page(crm_id: UUID, row_id: UUID, user: CurrentUser, session: Session) -> RowPage:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    row = await crm_row(session, crm, row_id)
    columns = await columns_of(session, row.table_id)
    context = await context_for(session, row.table_id)
    shown = (await shape(session, context, columns, [row]))[0]
    meanings = {
        column_id: role for role, column_id in crm.roles.items() if role in COLUMN_ROLES.values()
    }
    cells = [
        CellOut(
            column_id=column.id,
            title=column.title,
            kind=column.kind,
            meaning=meanings.get(str(column.id)),
            value=shown.cells.get(str(column.id)),
        )
        for column in columns
    ]
    links: list[tuple[UUID, str]] = []
    for column in await link_columns_of(session, row.table_id):
        target = table_key(crm.roles, UUID(str(column.options["table"])))
        if target is not None:
            links.extend((other, target) for other in await linked(session, column, row.id))
    linked_rows = list(
        await session.scalars(
            select(TableRow).where(TableRow.id.in_([other for other, _ in links]))
        )
    )
    names = await names_of(session, linked_rows)
    found = [
        Linked(id=other, name=names.get(other, NO_NAME), table=target) for other, target in links
    ]
    open_tasks = list(
        await session.scalars(
            select(CrmTask)
            .where(CrmTask.row_id == row.id, CrmTask.done.is_(False))
            .order_by(CrmTask.day, CrmTask.id)
        )
    )
    own = (await names_of(session, [row]))[row.id]
    return RowPage(
        id=row.id,
        table=table_key(crm.roles, row.table_id) or "",
        name=own,
        cells=cells,
        links=found,
        tasks=await shown_tasks(session, open_tasks),
    )

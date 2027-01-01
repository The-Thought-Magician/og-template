"""Lookups shared by the CRM routes: its tables and columns, the rows of its tables, names, and
the rows that a row links to."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BookTable, CrmBook, RowLink, TableColumn, TableRow, User
from app.tables.kinds import link_columns

NOT_A_ROW = "Pick a person, company or deal of this CRM."
NO_NAME = "Untitled"
NO_PERSON = "Team member"
FORMER = "Former member"
TABLE_KEYS = ("people", "companies", "deals")


async def crm_of_table(session: AsyncSession, table_id: UUID) -> CrmBook | None:
    """The CRM whose book holds this table, or None for any other table."""
    return await session.scalar(
        select(CrmBook)
        .join(BookTable, BookTable.book_id == CrmBook.book_id)
        .where(BookTable.id == table_id)
    )


def table_of(crm: CrmBook, key: str) -> UUID:
    return UUID(crm.roles[key])


async def stage_choices(session: AsyncSession, roles: dict[str, str]) -> list[dict[str, str]]:
    """The choices of the pipeline's stage column, in their order: the stages."""
    stage = await session.get(TableColumn, UUID(roles["deals.stage"]))
    assert stage is not None
    return list(stage.options["choices"])


async def crm_row(session: AsyncSession, crm: CrmBook, row_id: UUID) -> TableRow:
    """A person, company or deal of this CRM, else 422."""
    row = await session.scalar(
        select(TableRow).where(
            TableRow.id == row_id,
            TableRow.table_id.in_([table_of(crm, key) for key in TABLE_KEYS]),
        )
    )
    if row is None:
        raise HTTPException(422, NOT_A_ROW)
    return row


async def linked(session: AsyncSession, column: TableColumn, row_id: UUID) -> list[UUID]:
    """The ids of the rows that this row links to through a link column."""
    key, mine, other = link_columns(column)
    found = await session.scalars(
        select(other).where(RowLink.column_id == key, mine == row_id).order_by(RowLink.position)
    )
    return list(found)


async def link_columns_of(session: AsyncSession, table_id: UUID) -> list[TableColumn]:
    found = await session.scalars(
        select(TableColumn).where(TableColumn.table_id == table_id, TableColumn.kind == "link")
    )
    return list(found)


async def neighbours(session: AsyncSession, row: TableRow) -> list[UUID]:
    """The rows that the row links to, through any link of its table."""
    ids: list[UUID] = []
    for column in await link_columns_of(session, row.table_id):
        ids.extend(await linked(session, column, row.id))
    return ids


async def names_of(session: AsyncSession, rows: list[TableRow]) -> dict[UUID, str]:
    """The name of each row: the text of the first column of its table that is not a link. The
    partner of a link can sit before the table's own columns, so a link is never the name."""
    firsts: dict[UUID, str] = {}
    names: dict[UUID, str] = {}
    for row in rows:
        if row.table_id not in firsts:
            # Not app.tables.columns: that module imports this one through the guard.
            first = await session.scalar(
                select(TableColumn.id)
                .where(TableColumn.table_id == row.table_id, TableColumn.kind != "link")
                .order_by(TableColumn.position)
                .limit(1)
            )
            firsts[row.table_id] = "" if first is None else str(first)
        text = row.cells.get(firsts[row.table_id])
        names[row.id] = str(text) if text else NO_NAME
    return names


async def people_names(session: AsyncSession, user_ids: set[UUID]) -> dict[UUID, str]:
    """A person's name as the team sees it. Nobody's email is ever shown."""
    found = await session.execute(select(User.id, User.name).where(User.id.in_(list(user_ids))))
    return {user: name or NO_PERSON for user, name in found.all()}


def person_text(names: dict[UUID, str], user_id: UUID | None) -> str:
    """Who made something: None means the person has left the team."""
    return FORMER if user_id is None else names.get(user_id, FORMER)

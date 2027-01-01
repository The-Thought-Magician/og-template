"""Rows of a table: adding, changing, deleting, moving and reading them.

A row is written under its book's lock, so two writes to one row run one after the other and
each sees the other's cells. Adding rows also locks the team first, because the free limit of
rows counts all the team's books.
"""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.automations import hooks
from app.boards.access import find
from app.config import AppSettings, Settings
from app.crm import stages as crm_stages
from app.db import Session
from app.live_changes import BookTeller
from app.models import Book, BookTable, RowComment, TableColumn, TableRow
from app.order import BAD_BEFORE, end_of, ids_in_order, place, renumber
from app.tables.history import record, state_of
from app.tables.kinds import LinkEdit, Scope, check, store_links
from app.tables.shape import RowOut, columns_of, context_for, shape
from app.tables.tables import Before
from app.teams import find_team, is_pro

router = APIRouter(prefix="/api")

ROWS_PER_TABLE = 50_000
ROWS_PER_CALL = 500
UNKNOWN_COLUMN = "Pick a column of this table."
NOT_THIS_TABLE = "Pick rows of this table."
CHANGED_TWICE = "Change each row once."


class NewRow(BaseModel):
    cells: dict[str, object] = Field(default_factory=dict)


class NewRows(BaseModel):
    rows: list[NewRow] = Field(min_length=1, max_length=ROWS_PER_CALL)
    before: UUID | None = None


class RowChange(BaseModel):
    id: UUID
    cells: dict[str, object] = Field(default_factory=dict)


class RowChanges(BaseModel):
    rows: list[RowChange] = Field(min_length=1, max_length=ROWS_PER_CALL)


class RowIds(BaseModel):
    ids: list[UUID] = Field(max_length=ROWS_PER_CALL)


async def cells_to_store(
    scope: Scope,
    columns: list[TableColumn],
    cells: dict[str, object],
    number: int,
) -> tuple[dict[str, object], list[tuple[TableColumn, LinkEdit]]]:
    """What each given cell stores, and the link columns with what to write to them.

    A cell that is empty is left out of the first part, so it has no key in the row.
    """
    by_key = {str(column.id): column for column in columns}
    kept: dict[str, object] = {}
    links: list[tuple[TableColumn, LinkEdit]] = []
    for key, value in cells.items():
        column = by_key.get(key)
        if column is None:
            raise HTTPException(422, UNKNOWN_COLUMN)
        try:
            stored = await check(scope, column, value)
        except ValueError as error:
            raise HTTPException(422, f"Row {number}, {column.title}: {error}") from None
        if column.kind == "link":
            links.append((column, cast(LinkEdit, stored)))
        elif stored is not None:
            kept[key] = stored
    return kept, links


async def lock_for_rows(
    session: AsyncSession, table_id: UUID, user_id: UUID
) -> tuple[BookTable, Book]:
    """Locks the team, then the book, so the free rows of the team are counted under the lock."""
    _, book, _ = await find(session, BookTable, table_id, user_id, "member")
    await find_team(session, book.team_id, user_id, "member", lock=True)
    table, book, _ = await find(session, BookTable, table_id, user_id, "member", lock=True)
    return table, book


async def rows_room(session: AsyncSession, team_id: UUID, settings: AppSettings) -> int | None:
    """How many more rows the team's books can take, or None when a Pro team has no limit.
    The rows of a template do not count."""
    if await is_pro(session, team_id):
        return None
    in_team = (
        select(func.count())
        .select_from(TableRow)
        .join(BookTable, BookTable.id == TableRow.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .where(Book.team_id == team_id, Book.is_template.is_(False))
    )
    team_held = await session.scalar(in_team)
    return max(0, settings.free_team_rows - (team_held or 0))


async def check_room(
    session: AsyncSession, table_id: UUID, team_id: UUID, adding: int, settings: AppSettings
) -> None:
    held = await session.scalar(select(func.count()).where(TableRow.table_id == table_id))
    if (held or 0) + adding > ROWS_PER_TABLE:
        raise HTTPException(409, f"A table holds {ROWS_PER_TABLE} rows.")
    room = await rows_room(session, team_id, settings)
    if room is not None and adding > room:
        raise HTTPException(
            409,
            f"A free team holds {settings.free_team_rows} rows in all its books. "
            "Upgrade to Pro, or delete rows.",
        )


async def place_new(
    session: AsyncSession, table_id: UUID, new: list[TableRow], before: UUID | None
) -> None:
    """Puts the new rows in front of `before`, or at the end. They are flushed."""
    among = TableRow.table_id == table_id
    if before is None:
        start = await end_of(session, TableRow, among)
        for offset, row in enumerate(new):
            row.position = start + offset
        session.add_all(new)
        await session.flush()
        return
    ids = await ids_in_order(session, TableRow, among)
    if before not in ids:
        raise HTTPException(422, BAD_BEFORE)
    session.add_all(new)
    await session.flush()
    at = ids.index(before)
    await renumber(session, TableRow, ids[:at] + [row.id for row in new] + ids[at:])


async def write_new_rows(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    table_id: UUID,
    rows: list[NewRow],
    before: UUID | None,
    chain: hooks.Chain = hooks.ROOT,
) -> tuple[Book, list[RowOut]]:
    """Adds rows for this person, or for an automation's maker. The caller commits and tells."""
    table, book = await lock_for_rows(session, table_id, user_id)
    await check_room(session, table_id, book.team_id, len(rows), settings)
    columns = await columns_of(session, table_id)
    scope = Scope(session, book.team_id)
    now = datetime.now(UTC)
    new: list[TableRow] = []
    links: list[tuple[UUID, list[tuple[TableColumn, LinkEdit]]]] = []
    deals = await crm_stages.new_deals(session, table_id)
    for number, given in enumerate(rows, 1):
        kept, pairs = await cells_to_store(scope, columns, given.cells, number)
        if deals is not None:
            kept = deals.fill(kept, by_hand=True)
        row = TableRow(
            id=uuid4(),
            table_id=table.id,
            cells=kept,
            position=0,
            created_at=now,
            updated_at=now,
            created_by=user_id,
        )
        new.append(row)
        links.append((row.id, pairs))
    await place_new(session, table_id, new, before)
    for row_id, pairs in links:
        for column, edit in pairs:
            await store_links(session, column, row_id, edit)
    shown = await shape(session, await context_for(session, table_id), columns, new)
    await hooks.rows_made(session, settings, book.team_id, table_id, [row.id for row in new], chain)
    return book, shown


@router.post("/tables/{table_id}/rows", status_code=201)
async def add_rows(
    table_id: UUID,
    body: NewRows,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> list[RowOut]:
    book, shown = await write_new_rows(session, settings, user.id, table_id, body.rows, body.before)
    await session.commit()
    tell(book.team_id, book.id)
    return shown


async def write_changes(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    table_id: UUID,
    changes: list[RowChange],
    chain: hooks.Chain = hooks.ROOT,
) -> tuple[Book, list[RowOut]]:
    """Changes rows for this person, or for an automation's maker. The caller commits and tells."""
    _, book, _ = await find(session, BookTable, table_id, user_id, "member", lock=True)
    wanted = [change.id for change in changes]
    if len(set(wanted)) != len(wanted):
        raise HTTPException(422, CHANGED_TWICE)
    found = {
        row.id: row
        for row in await session.scalars(
            select(TableRow).where(TableRow.table_id == table_id, TableRow.id.in_(wanted))
        )
    }
    if len(found) != len(wanted):
        raise HTTPException(422, NOT_THIS_TABLE)
    columns = await columns_of(session, table_id)
    context = await context_for(session, table_id)
    scope = Scope(session, book.team_id)
    now = datetime.now(UTC)
    matched = await hooks.matches_before(session, settings, book.team_id, table_id, wanted)
    before = await state_of(session, context, columns, [found[change.id] for change in changes])
    cells_before = {row.id: dict(row.cells) for row in found.values()}
    changed: list[TableRow] = []
    keys: set[str] = set()
    for number, change in enumerate(changes, 1):
        row = found[change.id]
        kept, pairs = await cells_to_store(scope, columns, change.cells, number)
        others = {key: value for key, value in row.cells.items() if key not in change.cells}
        row.cells = {**others, **kept}
        row.updated_at = now
        keys.update(change.cells)
        for column, edit in pairs:
            await store_links(session, column, row.id, edit)
        changed.append(row)
    await session.flush()
    await crm_stages.after_change(session, table_id, columns, changed, cells_before, user_id, now)
    await record(session, context, columns, changed, before, user_id)
    shown = await shape(session, context, columns, changed)
    await hooks.rows_changed(
        session, settings, book.team_id, table_id, wanted, keys, matched, chain
    )
    return book, shown


@router.post("/tables/{table_id}/rows/change")
async def change_rows(
    table_id: UUID,
    body: RowChanges,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> list[RowOut]:
    book, shown = await write_changes(session, settings, user.id, table_id, body.rows)
    await session.commit()
    tell(book.team_id, book.id)
    return shown


@router.post("/tables/{table_id}/rows/delete", status_code=204)
async def delete_rows(
    table_id: UUID, body: RowIds, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    _, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    wanted = set(body.ids)
    held = await session.scalar(
        select(func.count()).where(TableRow.table_id == table_id, TableRow.id.in_(wanted))
    )
    if held != len(wanted):
        raise HTTPException(422, NOT_THIS_TABLE)
    await session.execute(delete(TableRow).where(TableRow.id.in_(wanted)))
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/rows/{row_id}/move", status_code=204)
async def move_row(
    row_id: UUID, body: Before, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    row, book, _ = await find(session, TableRow, row_id, user.id, "member", lock=True)
    await place(session, TableRow, TableRow.table_id == row.table_id, row.id, body.before)
    await session.commit()
    tell(book.team_id, book.id)


class ShownRow(RowOut):
    comments: int


@router.get("/rows/{row_id}")
async def show_row(row_id: UUID, user: CurrentUser, session: Session) -> ShownRow:
    row, _, _ = await find(session, TableRow, row_id, user.id, "viewer")
    columns = await columns_of(session, row.table_id)
    context = await context_for(session, row.table_id)
    shown = (await shape(session, context, columns, [row]))[0]
    held = await session.scalar(select(func.count()).where(RowComment.row_id == row_id))
    return ShownRow(id=shown.id, cells=shown.cells, comments=held or 0)

"""Imports a CSV file into a table: a look at it first, then the rows, into a new book, a new table
or an existing table.

The file is read as the Trello import reads its file: the size is checked while the body arrives,
and the reading runs off the event loop. Nothing is stored until the file has been read. The rows
are written under the team's lock, in one transaction, in batches, and the room for them is checked
before anything is made.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, NamedTuple
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.crm.stages import NewDeals, new_deals
from app.db import Session
from app.imports import body_of
from app.inputs import Colour, Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, TableColumn, TableRow
from app.order import end_of
from app.tables.books import BOOKS_PER_TEAM, books_held
from app.tables.csv_cells import stored
from app.tables.csv_read import MAX_COLUMNS, Sheet, read_sheet
from app.tables.kinds import Scope
from app.tables.rows import check_room
from app.tables.shape import columns_of
from app.tables.tables import TABLES_PER_BOOK
from app.tables.views_use import grid_view
from app.teams import find_team

router = APIRouter(prefix="/api")

BATCH = 1000
WHERE = "Say where the file goes: a new book, a new table or an existing table."
NOT_THIS_TEAM = "Pick a book of this team."
NOT_TARGET = "Links, people, files and worked-out columns cannot be a target."
PICK_COLUMN = "Pick a column of this table."
PICK_FROM = "Pick each column of the file once."
PICK_TO = "Pick each column of the table once."
UNKNOWN_TITLE = "The file has no column called {title}."
NOT_TARGETS = frozenset(
    {
        "link",
        "person",
        "file",
        "created_at",
        "updated_at",
        "created_by",
        "formula",
        "lookup",
        "rollup",
    }
)


class LookedColumn(BaseModel):
    title: str
    kind: str
    samples: list[str]


class Looked(BaseModel):
    columns: list[LookedColumn]
    rows: int


class Pairing(BaseModel):
    """A column of the file, by its title, and the column of the table it goes into."""

    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from", min_length=1, max_length=200)
    to: UUID


class IntoBook(BaseModel):
    into: Literal["book"]
    title: Title
    colour: Colour


class IntoTable(BaseModel):
    into: Literal["table"]
    book: UUID
    title: Title


class IntoExisting(BaseModel):
    into: Literal["existing"]
    table: UUID
    columns: list[Pairing] = Field(max_length=MAX_COLUMNS)


Where = IntoBook | IntoTable | IntoExisting
WHERE_ADAPTER = TypeAdapter(Annotated[Where, Field(discriminator="into")])


class Imported(BaseModel):
    book_id: UUID
    table_id: UUID
    rows: int
    # The cells left out, by the title of their column: each one did not fit its kind.
    left_out: dict[str, int]


@dataclass(frozen=True)
class Target:
    """A column of the file, the table column it goes into, and what that column checks."""

    title: str
    kind: str
    options: dict[str, Any]
    column_id: UUID
    index: int


class Written(NamedTuple):
    book: Book
    table_id: UUID
    rows: int
    left_out: dict[str, int]


def looked(sheet: Sheet) -> Looked:
    return Looked(
        columns=[
            LookedColumn(title=column.title, kind=column.kind, samples=column.samples)
            for column in sheet.columns
        ],
        rows=sheet.rows,
    )


def into_of(text: str) -> Where:
    try:
        return WHERE_ADAPTER.validate_json(text)
    except ValidationError:
        raise HTTPException(422, WHERE) from None


async def home_of(session: AsyncSession, where: IntoTable | IntoExisting, user_id: UUID) -> Book:
    """The book that a table or the target table is in, read without a lock."""
    if isinstance(where, IntoTable):
        book, _, _ = await find(session, Book, where.book, user_id, "member")
        return book
    _, book, _ = await find(session, BookTable, where.table, user_id, "member")
    return book


def new_columns(table_id: UUID, sheet: Sheet) -> tuple[list[TableColumn], list[Target]]:
    """One column for each column of the file, with the kind it was guessed to be."""
    columns: list[TableColumn] = []
    targets: list[Target] = []
    for index, column in enumerate(sheet.columns):
        column_id = uuid4()
        columns.append(
            TableColumn(
                id=column_id,
                table_id=table_id,
                title=column.title,
                kind=column.kind,
                options=column.options,
                position=index + 1,
            )
        )
        targets.append(
            Target(
                title=column.title,
                kind=column.kind,
                options=column.options,
                column_id=column_id,
                index=index,
            )
        )
    return columns, targets


def mapped(sheet: Sheet, columns: list[TableColumn], pairs: list[Pairing]) -> list[Target]:
    """The targets an existing table gets from the pairs: each column of the file and of the table
    once, and no column that a link, person, file or worked-out column is."""
    file_index = {column.title: index for index, column in enumerate(sheet.columns)}
    table_column = {str(column.id): column for column in columns}
    from_seen: set[str] = set()
    to_seen: set[UUID] = set()
    targets: list[Target] = []
    for pair in pairs:
        index = file_index.get(pair.from_)
        if index is None:
            raise HTTPException(422, UNKNOWN_TITLE.format(title=pair.from_))
        if pair.from_ in from_seen:
            raise HTTPException(422, PICK_FROM)
        from_seen.add(pair.from_)
        column = table_column.get(str(pair.to))
        if column is None:
            raise HTTPException(422, PICK_COLUMN)
        if column.kind in NOT_TARGETS:
            raise HTTPException(422, NOT_TARGET)
        if pair.to in to_seen:
            raise HTTPException(422, PICK_TO)
        to_seen.add(pair.to)
        targets.append(
            Target(
                title=column.title,
                kind=column.kind,
                options=column.options,
                column_id=column.id,
                index=index,
            )
        )
    return targets


async def write(
    session: AsyncSession,
    team_id: UUID,
    user_id: UUID,
    table_id: UUID,
    targets: list[Target],
    sheet: Sheet,
    deals: NewDeals | None = None,
) -> tuple[int, dict[str, int]]:
    """Writes the rows of the sheet into the table's target columns, in batches. A cell that does
    not fit its kind is left out and counted under its column's title. Call with the team locked.
    `deals` gives a CRM's deals their first stage when the file leaves it empty."""
    scope = Scope(session, team_id)
    start = await end_of(session, TableRow, TableRow.table_id == table_id)
    now = datetime.now(UTC)
    left: Counter[str] = Counter()
    for first in range(0, sheet.rows, BATCH):
        batch: list[dict[str, Any]] = []
        for number in range(first, min(first + BATCH, sheet.rows)):
            cells: dict[str, object] = {}
            for target in targets:
                text = sheet.columns[target.index].values[number]
                try:
                    value = await stored(scope, target.kind, target.options, text)
                except ValueError:
                    left[target.title] += 1
                    continue
                if value is not None:
                    cells[str(target.column_id)] = value
            if deals is not None:
                cells = deals.fill(cells, by_hand=False)
            batch.append(
                {
                    "id": uuid4(),
                    "table_id": table_id,
                    "cells": cells,
                    "position": start + number,
                    "created_at": now,
                    "updated_at": now,
                    "created_by": user_id,
                }
            )
        await session.execute(insert(TableRow), batch)
        # Other requests get the loop between batches. The checks above never wait on the database.
        await asyncio.sleep(0)
    return sheet.rows, dict(left)


async def fill_new(
    session: AsyncSession,
    team_id: UUID,
    user_id: UUID,
    table: BookTable,
    sheet: Sheet,
) -> tuple[int, dict[str, int]]:
    """Makes a table with the columns and rows of the file. Call with the room checked.

    The models have no relationships, so the table is flushed before its view and columns: the
    unit of work could otherwise write a view before the table it points to."""
    session.add(table)
    await session.flush()
    session.add(grid_view(table.id, 1))
    columns, targets = new_columns(table.id, sheet)
    session.add_all(columns)
    await session.flush()
    return await write(session, team_id, user_id, table.id, targets, sheet)


async def into_new_book(
    session: AsyncSession,
    team_id: UUID,
    user_id: UUID,
    settings: AppSettings,
    where: IntoBook,
    sheet: Sheet,
) -> Written:
    if await books_held(session, team_id, template=False) >= BOOKS_PER_TEAM:
        raise HTTPException(409, f"A team holds {BOOKS_PER_TEAM} books.")
    table_id = uuid4()
    await check_room(session, table_id, team_id, sheet.rows, settings)
    book = Book(team_id=team_id, title=where.title, colour=where.colour)
    session.add(book)
    await session.flush()
    table = BookTable(id=table_id, book_id=book.id, title=where.title, position=1)
    rows, left = await fill_new(session, team_id, user_id, table, sheet)
    return Written(book=book, table_id=table_id, rows=rows, left_out=left)


async def into_new_table(
    session: AsyncSession,
    team_id: UUID,
    user_id: UUID,
    settings: AppSettings,
    book: Book,
    where: IntoTable,
    sheet: Sheet,
) -> Written:
    held = await session.scalar(select(func.count()).where(BookTable.book_id == book.id))
    if (held or 0) >= TABLES_PER_BOOK:
        raise HTTPException(409, f"A book holds {TABLES_PER_BOOK} tables.")
    table_id = uuid4()
    await check_room(session, table_id, team_id, sheet.rows, settings)
    table = BookTable(
        id=table_id,
        book_id=book.id,
        title=where.title,
        position=await end_of(session, BookTable, BookTable.book_id == book.id),
    )
    rows, left = await fill_new(session, team_id, user_id, table, sheet)
    return Written(book=book, table_id=table_id, rows=rows, left_out=left)


@router.post("/teams/{team_id}/import/csv/look")
async def look_csv(team_id: UUID, request: Request, user: CurrentUser, session: Session) -> Looked:
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    await find_team(session, team_id, user_id, "member")
    # The file can take a while to arrive, so no transaction is held meanwhile.
    await session.rollback()
    raw = await body_of(request)
    sheet = await asyncio.to_thread(read_sheet, raw)
    return looked(sheet)


@router.post("/teams/{team_id}/import/csv", status_code=201)
async def import_csv(
    team_id: UUID,
    request: Request,
    into: str,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> Imported:
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    where = into_of(into)
    await find_team(session, team_id, user_id, "member")
    if not isinstance(where, IntoBook):
        home = await home_of(session, where, user_id)
        if home.team_id != team_id:
            raise HTTPException(422, NOT_THIS_TEAM)
    # The file can take a while to arrive, so no transaction is held meanwhile.
    await session.rollback()
    raw = await body_of(request)
    sheet = await asyncio.to_thread(read_sheet, raw)
    await find_team(session, team_id, user_id, "member", lock=True)
    if isinstance(where, IntoBook):
        made = await into_new_book(session, team_id, user_id, settings, where, sheet)
    elif isinstance(where, IntoTable):
        book, _, _ = await find(session, Book, where.book, user_id, "member", lock=True)
        made = await into_new_table(session, team_id, user_id, settings, book, where, sheet)
    else:
        table, book, _ = await find(session, BookTable, where.table, user_id, "member", lock=True)
        targets = mapped(sheet, await columns_of(session, table.id), where.columns)
        await check_room(session, table.id, team_id, sheet.rows, settings)
        deals = await new_deals(session, table.id)
        rows, left = await write(session, team_id, user_id, table.id, targets, sheet, deals)
        made = Written(book=book, table_id=table.id, rows=rows, left_out=left)
    await session.commit()
    tell(team_id, made.book.id)
    return Imported(
        book_id=made.book.id,
        table_id=made.table_id,
        rows=made.rows,
        left_out=made.left_out,
    )

"""Columns of a table: what each holds, its options, its order, and its removal.

The first column is the name of its table, so it must stay a name kind and cannot be removed.
Changing a kind or the choices of a column converts its cells, and a dry run only counts the
values that would be lost. A change or removal that would break a formula, lookup or rollup of the
book is refused, because the total would no longer work out.
"""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel
from sqlalchemy import ARRAY, Text, Uuid, case, cast, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.crm.guard import refuse_column_in_crm, refuse_stage_removed
from app.db import Session
from app.inputs import Title
from app.live_changes import BookTeller
from app.models import BookTable, TableColumn, TableRow
from app.order import arrange, end_of, ids_in_order, place
from app.tables.computed import (
    check_after,
    read_computed,
    settle,
    shown_options,
)
from app.tables.computed_kinds import COMPUTED
from app.tables.form_rules import FORM_KINDS, refuse_on_form
from app.tables.formula_parse import FormulaError
from app.tables.kinds import (
    CHOICE_KINDS,
    KINDS,
    NAME_KINDS,
    Scope,
    choices_from,
    convert,
    zone_of,
)
from app.tables.kinds import settle as settle_basic
from app.tables.reads import Context
from app.tables.shape import context_for
from app.tables.tables import Before
from app.tables.views_use import after_removal, check_views

router = APIRouter(prefix="/api")

COLUMNS_PER_TABLE = 100
WRITE_BATCH = 1000
TAKEN = "A column in this table already has that title."
NAME_ONLY = "The first column is the name of its table. Use text, a number or a date for it."
NAME_GONE = "The first column is the name of its table. It cannot be removed."
LINK_KIND = "A link or file column keeps its kind."
LINK_TABLE = "A link keeps the table it leads to."
LINK_BOOK = "Link to a table of this book."
COMPUTED_OPTIONS = "Give the formula, lookup or rollup options."


def known(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError("Pick a kind from the list.")
    return kind


Kind = Annotated[str, AfterValidator(known)]


class NewColumn(BaseModel):
    title: Title
    kind: Kind
    options: dict[str, Any] | None = None


class ColumnChange(BaseModel):
    title: Title | None = None
    kind: Kind | None = None
    options: dict[str, Any] | None = None
    # The zone that dates keep their day in when their time is switched on or off.
    zone: str = "UTC"


class ColumnOut(BaseModel):
    id: UUID
    title: str
    kind: str
    options: dict[str, Any]


def out(column: TableColumn, ctx: Context) -> ColumnOut:
    return ColumnOut(
        id=column.id,
        title=column.title,
        kind=column.kind,
        options=shown_options(column, ctx),
    )


def is_name(kind: str, options: dict[str, Any]) -> bool:
    """A name is a text, number or date, or a formula whose result is one of those."""
    if kind == "formula":
        return options.get("result") in ("text", "number", "date")
    return kind in NAME_KINDS


def options_for(kind: str, raw: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return settle_basic(kind, raw, current)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


async def computed_options(
    session: AsyncSession,
    table_id: UUID,
    column_id: UUID,
    kind: str,
    raw: dict[str, Any],
    title: str,
) -> dict[str, Any]:
    """The options of a formula, lookup or rollup, checked against the book's columns."""
    ctx = await context_for(session, table_id)
    try:
        return settle(table_id, ctx, kind, raw, column_id, title)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


async def title_taken(
    session: AsyncSession, table_id: UUID, title: str, *, except_id: UUID | None = None
) -> bool:
    """Titles are unique in a table whatever their case. Call with the book locked."""
    query = select(TableColumn.id).where(
        TableColumn.table_id == table_id, func.lower(TableColumn.title) == func.lower(title)
    )
    if except_id is not None:
        query = query.where(TableColumn.id != except_id)
    return await session.scalar(query) is not None


async def first_column(session: AsyncSession, table_id: UUID) -> TableColumn | None:
    return await session.scalar(
        select(TableColumn)
        .where(TableColumn.table_id == table_id)
        .order_by(TableColumn.position, TableColumn.id)
        .limit(1)
    )


def in_order(ctx: Context, order: list[UUID]) -> dict[UUID, TableColumn]:
    """The columns of a table as they would stand in this order: copies, with their places."""
    copies: dict[UUID, TableColumn] = {}
    for place_no, column_id in enumerate(order):
        was = ctx.columns[str(column_id)]
        copies[column_id] = TableColumn(
            id=was.id,
            table_id=was.table_id,
            title=was.title,
            kind=was.kind,
            options=was.options,
            position=place_no,
        )
    return copies


async def free_title(session: AsyncSession, table_id: UUID, title: str) -> str:
    """The title, or the title with the first number after it that no column of the table has."""
    candidate, number = title, 1
    while await title_taken(session, table_id, candidate):
        number += 1
        candidate = f"{title} {number}"
    return candidate


async def pair_up(session: AsyncSession, table: BookTable, column: TableColumn) -> None:
    """Makes the partner column in the linked table, and points each side at the other.

    Call after the column is flushed: when the link leads to this table, the partner needs a
    place in it too, and the column already counts.
    """
    other = await session.scalar(
        select(BookTable).where(
            BookTable.id == UUID(column.options["table"]), BookTable.book_id == table.book_id
        )
    )
    if other is None:
        raise HTTPException(422, LINK_BOOK)
    held = await session.scalar(select(func.count()).where(TableColumn.table_id == other.id))
    if (held or 0) + 1 > COLUMNS_PER_TABLE:
        raise HTTPException(409, f"A table holds {COLUMNS_PER_TABLE} columns.")
    partner = TableColumn(
        id=uuid4(),
        table_id=other.id,
        title=await free_title(session, other.id, table.title),
        kind="link",
        options={"table": str(table.id), "partner": str(column.id)},
        position=await end_of(session, TableColumn, TableColumn.table_id == other.id),
    )
    column.options = {"table": str(other.id), "partner": str(partner.id)}
    session.add(partner)


async def strip_cells(session: AsyncSession, table_id: UUID, column_id: UUID) -> None:
    """Takes the column's values out of every row of the table."""
    await session.execute(
        update(TableRow)
        .where(TableRow.table_id == table_id, TableRow.cells.has_key(str(column_id)))
        .values(cells=TableRow.cells.op("-", return_type=JSONB)(str(column_id)))
    )


async def held_values(
    session: AsyncSession, ctx: Context, column: TableColumn
) -> list[tuple[UUID, object]]:
    """The id of each row that holds a value in the column, and the value.

    A worked-out column holds no cells, so its values are worked out here, as text in UTC.
    """
    if column.kind in COMPUTED:
        value = read_computed(column, TableRow, ctx)
        found = await session.execute(
            select(TableRow.id, value).where(TableRow.table_id == column.table_id)
        )
        shown: list[tuple[UUID, object]] = []
        for row_id, raw in found.all():
            if raw is not None:
                shown.append((row_id, _text(raw)))
        return shown
    key = str(column.id)
    found = await session.execute(
        select(TableRow.id, TableRow.cells[key]).where(
            TableRow.table_id == column.table_id, TableRow.cells.has_key(key)
        )
    )
    return [(row_id, value) for row_id, value in found.all()]


def _text(raw: object) -> object:
    """A worked-out value as the text another kind reads: numbers and days as text."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, Decimal):
        return format(raw.normalize(), "f")
    if isinstance(raw, datetime):
        return raw.astimezone(UTC).isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    return str(raw)


async def options_after(
    session: AsyncSession,
    table_id: UUID,
    column: TableColumn,
    kind: str,
    sent: dict[str, Any] | None,
    ctx: Context,
    title: str,
) -> dict[str, Any]:
    """The options a column gets. Without options sent, choices keep theirs, and any other kind
    that becomes a choice gets the choices made from its values. `title` is the column's title
    after this change."""
    if kind in COMPUTED:
        if sent is None:
            if kind == column.kind:
                return column.options
            raise HTTPException(422, COMPUTED_OPTIONS)
        return await computed_options(session, table_id, column.id, kind, sent, title)
    if sent is not None:
        return options_for(kind, sent, column.options)
    if kind == column.kind:
        return column.options
    if kind in CHOICE_KINDS:
        if column.kind in CHOICE_KINDS:
            return column.options
        values = [value for _, value in await held_values(session, ctx, column)]
        return choices_from(column, values)
    return options_for(kind, {}, None)


async def reshape(
    session: AsyncSession,
    team_id: UUID,
    ctx: Context,
    column: TableColumn,
    kind: str,
    options: dict[str, Any],
    zone: ZoneInfo,
) -> tuple[int, list[tuple[UUID, object]]]:
    """The rows whose value changes under the new kind and options, with the new value (None to
    empty the cell), and how many values are lost."""
    if kind in COMPUTED:
        # A worked-out kind holds no cells: the values it had are dropped, and counted as lost.
        if column.kind in COMPUTED:
            return 0, []
        held = await held_values(session, ctx, column)
        return len(held), [(row_id, None) for row_id, _ in held]
    new = TableColumn(
        id=column.id,
        table_id=column.table_id,
        title=column.title,
        kind=kind,
        options=options,
        position=column.position,
    )
    scope = Scope(session, team_id)
    lost = 0
    changes: list[tuple[UUID, object]] = []
    worked_out = column.kind in COMPUTED
    for row_id, old in await held_values(session, ctx, column):
        value, gone = await convert(scope, column, new, old, zone)
        lost += gone
        if worked_out:
            if value is not None:
                changes.append((row_id, value))
        elif value != old:
            changes.append((row_id, value))
    return lost, changes


async def write_cells(
    session: AsyncSession, column: TableColumn, changes: list[tuple[UUID, object]]
) -> None:
    """Writes only the column's cell of each row, a batch of rows at a time, in SQL."""
    key = str(column.id)
    for start in range(0, len(changes), WRITE_BATCH):
        batch = changes[start : start + WRITE_BATCH]
        listed = (
            func.unnest(
                cast(literal([row for row, _ in batch], ARRAY(Uuid)), ARRAY(Uuid)),
                cast(
                    literal(
                        [None if value is None else json.dumps(value) for _, value in batch],
                        ARRAY(Text),
                    ),
                    ARRAY(Text),
                ),
            )
            .table_valued("id", "value")
            .render_derived()
        )
        set_cell = case(
            (
                listed.c.value.is_(None),
                TableRow.cells.op("-", return_type=JSONB)(key),
            ),
            else_=TableRow.cells.op("||", return_type=JSONB)(
                func.jsonb_build_object(key, cast(listed.c.value, JSONB))
            ),
        )
        await session.execute(
            update(TableRow)
            .where(TableRow.id == listed.c.id)
            .values(cells=set_cell)
            .execution_options(synchronize_session=False)
        )


@router.post("/tables/{table_id}/columns", status_code=201)
async def add_column(
    table_id: UUID,
    body: NewColumn,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> ColumnOut:
    table, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    held = await session.scalar(select(func.count()).where(TableColumn.table_id == table_id))
    if (held or 0) >= COLUMNS_PER_TABLE:
        raise HTTPException(409, f"A table holds {COLUMNS_PER_TABLE} columns.")
    if await title_taken(session, table_id, body.title):
        raise HTTPException(409, TAKEN)
    if body.kind == "file" and settings.storage_provider is None:
        raise HTTPException(422, "Files are off, so there are no file columns.")
    column_id = uuid4()
    if body.kind in COMPUTED:
        options = await computed_options(
            session, table_id, column_id, body.kind, body.options or {}, body.title
        )
    else:
        options = options_for(body.kind, body.options or {}, None)
    column = TableColumn(
        id=column_id,
        table_id=table_id,
        title=body.title,
        kind=body.kind,
        options=options,
        position=await end_of(session, TableColumn, TableColumn.table_id == table_id),
    )
    session.add(column)
    if body.kind == "link":
        await session.flush()
        await pair_up(session, table, column)
    await session.commit()
    tell(book.team_id, book.id)
    return out(column, await context_for(session, table_id))


async def change_kind(
    session: AsyncSession,
    team_id: UUID,
    column: TableColumn,
    kind: str,
    sent: dict[str, Any] | None,
    zone: ZoneInfo,
    title: str,
    *,
    dry: bool,
) -> int:
    """Changes a column's kind, options and title, and converts its values. Returns the values
    lost. A dry run writes nothing. Every check runs first. Does not commit."""
    if kind != column.kind and {"link", "file"} & {kind, column.kind}:
        raise HTTPException(422, LINK_KIND)
    if column.kind == "link" and sent is not None:
        raise HTTPException(422, LINK_TABLE)
    ctx = await context_for(session, column.table_id)
    head = await first_column(session, column.table_id)
    options = await options_after(session, column.table_id, column, kind, sent, ctx, title)
    if head is not None and head.id == column.id and not is_name(kind, options):
        raise HTTPException(422, NAME_ONLY)
    if kind != column.kind and kind not in FORM_KINDS:
        await refuse_on_form(session, column.table_id, column.id)
    lost, changes = 0, []
    if kind != column.kind:
        await refuse_column_in_crm(session, column, kind=True)
    await refuse_stage_removed(session, column, options)
    if kind != column.kind or options != column.options:
        changed = TableColumn(
            id=column.id,
            table_id=column.table_id,
            title=title,
            kind=kind,
            options=options,
            position=column.position,
        )
        # Every check runs before anything is written, dry runs included.
        try:
            check_after(ctx, {column.id: changed})
        except FormulaError as error:
            raise HTTPException(409, str(error)) from None
        after = replace(ctx, columns={**ctx.columns, str(column.id): changed})
        await check_views(session, team_id, column.table_id, after)
        lost, changes = await reshape(session, team_id, ctx, column, kind, options, zone)
    if dry:
        return lost
    if changes:
        await write_cells(session, column, changes)
    column.kind = kind
    column.options = options
    column.title = title
    return lost


@router.post("/columns/{column_id}", status_code=204, response_model=None)
async def change_column(
    column_id: UUID,
    body: ColumnChange,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
    dry: bool = False,
) -> JSONResponse | None:
    column, book, _ = await find(session, TableColumn, column_id, user.id, "member", lock=True)
    kind = body.kind or column.kind
    zone = zone_of(body.zone)
    if body.title is not None and await title_taken(
        session, column.table_id, body.title, except_id=column.id
    ):
        raise HTTPException(409, TAKEN)
    title = column.title if body.title is None else body.title
    lost = await change_kind(
        session, book.team_id, column, kind, body.options, zone, title, dry=dry
    )
    if dry:
        return JSONResponse({"lost": lost})
    await session.commit()
    tell(book.team_id, book.id)
    return None


@router.post("/columns/{column_id}/move", status_code=204)
async def move_column(
    column_id: UUID, body: Before, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    column, book, _ = await find(session, TableColumn, column_id, user.id, "member", lock=True)
    among = TableColumn.table_id == column.table_id
    order = arrange(await ids_in_order(session, TableColumn, among), column.id, body.before)
    new_head = await session.get(TableColumn, order[0])
    if new_head is None or not is_name(new_head.kind, new_head.options):
        raise HTTPException(422, NAME_ONLY)
    # The first column is the name that links and totals read, so a new order can make a loop.
    ctx = await context_for(session, column.table_id)
    moved = in_order(ctx, order)
    try:
        check_after(ctx, moved)
    except FormulaError as error:
        raise HTTPException(409, str(error)) from None
    await check_views(
        session,
        book.team_id,
        column.table_id,
        replace(ctx, columns={**ctx.columns, **{str(k): v for k, v in moved.items()}}),
    )
    await place(session, TableColumn, among, column.id, body.before)
    await session.commit()
    tell(book.team_id, book.id)


async def drop_column(session: AsyncSession, team_id: UUID, column: TableColumn) -> None:
    """Removes a column, its partner link and its values, after every check. Does not commit."""
    await refuse_column_in_crm(session, column, kind=False)
    head = await first_column(session, column.table_id)
    if head is not None and head.id == column.id:
        raise HTTPException(422, NAME_GONE)
    await refuse_on_form(session, column.table_id, column.id)
    ids = [column.id]
    if column.kind == "link":
        ids.append(UUID(column.options["partner"]))
    ctx = await context_for(session, column.table_id)
    try:
        check_after(ctx, {gone: None for gone in ids})
    except FormulaError as error:
        raise HTTPException(409, str(error)) from None
    await after_removal(session, team_id, ctx, ids)
    if column.kind != "link":
        await strip_cells(session, column.table_id, column.id)
    await session.execute(delete(TableColumn).where(TableColumn.id.in_(ids)))


@router.delete("/columns/{column_id}", status_code=204)
async def remove_column(
    column_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    column, book, _ = await find(session, TableColumn, column_id, user.id, "member", lock=True)
    await drop_column(session, book.team_id, column)
    await session.commit()
    tell(book.team_id, book.id)

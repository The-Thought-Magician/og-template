"""Makes a book from one of our templates, with the checks and writes that the routes make.

Call with the team locked, inside the request's transaction. The sample is written in four passes,
because each one reads what the one before made: plain and link columns first (a link makes its
partner in the other table), then the worked-out columns (they read the links), then the rows (a
link cell names rows of another table), then the views and the forms (they read every column).
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AppSettings
from app.models import Book, BookTable, TableColumn, TableForm, TableRow, TableView
from app.order import end_of
from app.tables.columns import pair_up
from app.tables.computed import settle as settle_computed
from app.tables.computed_kinds import COMPUTED
from app.tables.form_rules import DAILY_LIMIT, THANKS, FieldIn, checked_fields
from app.tables.kinds import Scope, settle, store_links
from app.tables.reads import Context
from app.tables.rows import cells_to_store, check_room, place_new
from app.tables.samples import Sample, SampleColumn, SampleForm, SampleTable
from app.tables.shape import columns_of, context_for
from app.tables.view_options import settle_view
from app.tables.views_use import grid_view

# The view options that name one column by its title.
COLUMN_KEYS = frozenset({"by", "date", "end", "column", "group", "cover", "split"})


async def table_titled(session: AsyncSession, book_id: UUID, title: str) -> BookTable:
    found = await session.scalar(
        select(BookTable).where(BookTable.book_id == book_id, BookTable.title == title)
    )
    if found is None:
        raise LookupError(f"Sample table {title} is missing.")
    return found


async def column_titled(session: AsyncSession, table_id: UUID, title: str) -> TableColumn:
    found = await session.scalar(
        select(TableColumn).where(TableColumn.table_id == table_id, TableColumn.title == title)
    )
    if found is None:
        raise LookupError(f"Sample column {title} is missing.")
    return found


async def titles_of(session: AsyncSession, table_id: UUID) -> dict[str, TableColumn]:
    return {column.title: column for column in await columns_of(session, table_id)}


async def plain_column(session: AsyncSession, table: BookTable, spec: SampleColumn) -> TableColumn:
    """A column that holds values, or a link. A link's partner is made in the other table."""
    kind = spec["kind"]
    raw: dict[str, Any] = dict(spec.get("options", {}))
    if kind == "link":
        target = await table_titled(session, table.book_id, raw["table"])
        raw = {"table": str(target.id)}
    column = TableColumn(
        id=uuid4(),
        table_id=table.id,
        title=spec["title"],
        kind=kind,
        options=settle(kind, raw),
        position=await end_of(session, TableColumn, TableColumn.table_id == table.id),
    )
    session.add(column)
    await session.flush()
    if kind == "link":
        await pair_up(session, table, column)
        await session.flush()
    return column


async def target_of(session: AsyncSession, link: TableColumn, title: str) -> TableColumn:
    """A column of the table a link leads to, by its title."""
    return await column_titled(session, UUID(link.options["table"]), title)


async def computed_column(
    session: AsyncSession, table: BookTable, spec: SampleColumn
) -> TableColumn:
    """A formula, lookup or rollup, with its names resolved to the ids the routes store."""
    kind = spec["kind"]
    raw: dict[str, Any] = dict(spec.get("options", {}))
    if kind != "formula":
        link = await column_titled(session, table.id, raw["link"])
        resolved: dict[str, Any] = {"link": str(link.id)}
        if "count" in raw:
            resolved["count"] = raw["count"]
        if "column" in raw:
            other = await target_of(session, link, raw["column"])
            resolved["column"] = str(other.id)
        raw = resolved
    column_id = uuid4()
    ctx: Context = await context_for(session, table.id)
    column = TableColumn(
        id=column_id,
        table_id=table.id,
        title=spec["title"],
        kind=kind,
        options=settle_computed(table.id, ctx, kind, raw, column_id, spec["title"]),
        position=await end_of(session, TableColumn, TableColumn.table_id == table.id),
    )
    session.add(column)
    await session.flush()
    return column


def choice_id(column: TableColumn, name: str) -> str:
    for choice in column.options["choices"]:
        if choice["name"] == name:
            return str(choice["id"])
    raise LookupError(f"Sample choice {name} is missing.")


def encoded(column: TableColumn, value: object, today: date) -> object:
    """A sample value as the cell stores it: days become dates, names become choice ids."""
    if column.kind == "date" and isinstance(value, int):
        return (today + timedelta(days=value)).isoformat()
    if column.kind == "choice" and isinstance(value, str):
        return choice_id(column, value)
    if column.kind == "choices" and isinstance(value, list):
        return [choice_id(column, str(name)) for name in value]
    return value


async def row_ids_by_name(session: AsyncSession, table_id: UUID) -> dict[str, str]:
    """The rows of a table by the text of their name column."""
    first = (await columns_of(session, table_id))[0]
    found = await session.scalars(select(TableRow).where(TableRow.table_id == table_id))
    return {str(row.cells.get(str(first.id))): str(row.id) for row in found}


async def write_rows(
    session: AsyncSession,
    team_id: UUID,
    user_id: UUID,
    settings: AppSettings,
    tables: list[tuple[BookTable, SampleTable]],
    *,
    sample: bool = False,
) -> tuple[list[list[UUID]], list[str]]:
    """Writes the example rows of every table, then their links to the rows of the other tables.
    A row whose values do not fit is left out alone. A link to a name that no row has is left out.
    Returns the ids of the rows made, by table, and the sentences of what was left out."""
    total = sum(len(spec["rows"]) for _, spec in tables)
    await check_room(session, tables[0][0].id, team_id, total, settings)
    scope = Scope(session, team_id)
    now = datetime.now(UTC)
    today = now.date()
    written: list[tuple[list[TableColumn], list[tuple[TableRow, dict[str, list[str]]]]]] = []
    made_ids: list[list[UUID]] = []
    left_out: list[str] = []
    for table, spec in tables:
        columns = await columns_of(session, table.id)
        by_title = {column.title: column for column in columns}
        made: list[tuple[TableRow, dict[str, list[str]]]] = []
        for number, given in enumerate(spec["rows"], 1):
            try:
                cells: dict[str, Any] = {}
                links: dict[str, list[str]] = {}
                for title, value in given.items():
                    column = by_title[title]
                    if column.kind == "link":
                        links[str(column.id)] = value
                    else:
                        cells[str(column.id)] = encoded(column, value, today)
                row = TableRow(
                    id=uuid4(),
                    table_id=table.id,
                    cells={},
                    position=0,
                    created_at=now,
                    updated_at=now,
                    created_by=user_id,
                    sample=sample,
                )
                kept, _ = await cells_to_store(scope, columns, cells, len(made) + 1)
            except (HTTPException, LookupError, ValueError):
                reason = f"Row {number} of {table.title} is left out: a value does not fit."
                left_out.append(reason)
                continue
            row.cells = kept
            made.append((row, links))
        await place_new(session, table.id, [row for row, _ in made], None)
        written.append((columns, made))
        made_ids.append([row.id for row, _ in made])
    # Every table has its rows now, so a link can name a row of a table after it in the book.
    for columns, made in written:
        by_id = {str(column.id): column for column in columns}
        for number, (row, links) in enumerate(made, 1):
            for key, names in links.items():
                target = await row_ids_by_name(session, UUID(by_id[key].options["table"]))
                missing = [name for name in names if name not in target]
                if missing:
                    left_out.append(
                        f"A link in row {number} of {by_id[key].title} is left out: "
                        f"no row is named {', '.join(missing)}."
                    )
                ids = [target[name] for name in names if name in target]
                _, pairs = await cells_to_store(scope, columns, {key: ids}, number)
                for linked, edit in pairs:
                    await store_links(session, linked, row.id, edit)
    return made_ids, left_out


def view_refs(raw: dict[str, Any], by_title: dict[str, TableColumn]) -> dict[str, Any]:
    """The options of a sample view with its column titles replaced by ids."""
    shown: dict[str, Any] = {}
    for key, value in raw.items():
        if key in COLUMN_KEYS:
            shown[key] = str(by_title[value].id)
        elif key == "sort":
            shown[key] = [
                {"column": str(by_title[item["column"]].id), "dir": item["dir"]} for item in value
            ]
        else:
            shown[key] = value
    return shown


async def write_forms(
    session: AsyncSession, book_id: UUID, forms: tuple[SampleForm, ...] | list[SampleForm]
) -> list[UUID]:
    made: list[UUID] = []
    for spec in forms:
        table = await table_titled(session, book_id, spec["table"])
        by_title = await titles_of(session, table.id)
        fields = [
            FieldIn(
                column=by_title[field["column"]].id,
                label=field["label"],
                help=field.get("help", ""),
                required=field.get("required", False),
            )
            for field in spec["fields"]
        ]
        form_id = uuid4()
        session.add(
            TableForm(
                id=form_id,
                table_id=table.id,
                title=spec["title"],
                about=spec["about"],
                fields=await checked_fields(session, table.id, fields),
                thanks=THANKS,
                token_hash=None,
                open=True,
                daily_limit=DAILY_LIMIT,
            )
        )
        await session.flush()
        made.append(form_id)
    return made


async def make_book(
    session: AsyncSession,
    settings: AppSettings,
    team_id: UUID,
    user_id: UUID,
    title: str,
    colour: str,
    sample: Sample,
) -> Book:
    """A book made from one of ours. Call with the team locked."""
    book = Book(team_id=team_id, title=title, colour=colour)
    session.add(book)
    await session.flush()
    tables: list[tuple[BookTable, SampleTable]] = []
    for position, spec in enumerate(sample["tables"], 1):
        table = BookTable(book_id=book.id, title=spec["title"], position=position)
        session.add(table)
        await session.flush()
        session.add(grid_view(table.id, 1))
        tables.append((table, spec))
    # Every name column first: a link adds its partner to the other table, which must not come
    # before the name of that table.
    for table, spec in tables:
        await plain_column(session, table, spec["columns"][0])
    for table, spec in tables:
        for column_spec in spec["columns"][1:]:
            if column_spec["kind"] not in COMPUTED:
                await plain_column(session, table, column_spec)
    for table, spec in tables:
        for column_spec in spec["columns"]:
            if column_spec["kind"] in COMPUTED:
                await computed_column(session, table, column_spec)
    await write_rows(session, team_id, user_id, settings, tables)
    for table, spec in tables:
        by_title = await titles_of(session, table.id)
        ctx = await context_for(session, table.id)
        for position, view in enumerate(spec["views"], 2):
            options = await settle_view(
                session,
                team_id,
                ctx,
                table.id,
                view["kind"],
                view_refs(view["options"], by_title),
            )
            session.add(
                TableView(
                    id=uuid4(),
                    table_id=table.id,
                    title=view["title"],
                    kind=view["kind"],
                    options=options,
                    position=position,
                )
            )
    await write_forms(session, book.id, sample["forms"])
    await session.flush()
    return book

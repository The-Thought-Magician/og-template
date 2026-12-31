"""Exports the rows of a table as CSV, in the order and columns a view shows, as people read them.

The rows come through the query route's code, a batch at a time, so a filter, a search and a sort
mean the same here. The first batch is read before the answer starts, so a query that takes too
long is still answered with its sentence. A later batch that runs out of time ends the file early,
because the answer has already started.

A choice, a person, a link and a file show their names, never an id or an email address. A text
that starts like a formula gets an apostrophe in front, so a spreadsheet does not run it. A number
does not, because a minus sign is a number and not a formula.
"""

import csv
import io
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import BookTable, TableColumn, TableView
from app.tables.filters import TEXT_LIMIT
from app.tables.history import name_of, people_of
from app.tables.kinds import CHOICE_KINDS, zone_of
from app.tables.query import MAX_SORTS, PAGE, Cursor, QueryBody, QueryOut, SortBy, guarded, run
from app.tables.reads import Context, family
from app.tables.shape import RowOut, columns_of, context_for
from app.tables.view_options import NAME_HIDDEN

router = APIRouter(prefix="/api")

HIDDEN_LIMIT = 100
NO_VIEW = "Pick a view of this table."
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
# The families that are written as they are: a number, a day, a moment and a checkbox.
PLAIN = frozenset({"number", "date", "moment", "checkbox"})
NAME_MAX = 100


class ExportBody(BaseModel):
    view: UUID | None = None
    filter: object | None = None
    search: str | None = Field(default=None, max_length=TEXT_LIMIT)
    sort: list[SortBy] = Field(default_factory=list, max_length=MAX_SORTS)
    hidden: list[UUID] = Field(default_factory=list, max_length=HIDDEN_LIMIT)
    zone: str = "UTC"


@dataclass(frozen=True)
class Names:
    """What a cell shows by name: the people of the team, and each choice column's names by id."""

    people: dict[UUID, str | None]
    choices: dict[str, dict[str, str]]


@dataclass(frozen=True)
class Export:
    """Everything a file needs, read once before the answer starts."""

    team_id: UUID
    table_id: UUID
    columns: list[TableColumn]
    query: QueryBody
    zone: ZoneInfo
    shown: list[tuple[TableColumn, str]]
    context: Context
    names: Names


def formula_safe(text: str) -> str:
    """A text that starts like a formula gets an apostrophe in front, so it is shown, not run."""
    return "'" + text if text.startswith(FORMULA_STARTS) else text


def plain_text(
    column: TableColumn, value_family: str, value: object, names: Names, zone: ZoneInfo
) -> str:
    """A cell as its name or its value, before the formula guard."""
    if value_family == "checkbox":
        return "Yes" if value is True else "No"
    if value is None:
        return ""
    if value_family == "moment":
        return datetime.fromisoformat(str(value)).astimezone(zone).isoformat()
    if value_family == "choice":
        return names.choices.get(str(column.id), {}).get(str(value), "")
    if value_family == "choices":
        known = names.choices.get(str(column.id), {})
        return ", ".join(known.get(str(item), "") for item in cast(list[str], value))
    if value_family == "person":
        return name_of(names.people, UUID(str(value)))
    if value_family == "link":
        rows = cast(dict[str, list[dict[str, str]]], value)["rows"]
        return ", ".join(item["name"] for item in rows)
    if value_family == "file":
        return ", ".join(item["name"] for item in cast(list[dict[str, str]], value))
    if value_family == "lookup":
        return ", ".join(cast(dict[str, list[str]], value)["values"])
    return str(value)


def as_text(
    column: TableColumn, value_family: str, value: object, names: Names, zone: ZoneInfo
) -> str:
    text = plain_text(column, value_family, value, names, zone)
    return text if value_family in PLAIN else formula_safe(text)


def encode_rows(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n").writerows(rows)
    return buffer.getvalue().encode()


def disposition(title: str) -> str:
    """The file name for the table's title: letters, digits and a few marks; the rest become _.

    The plain name is ASCII, because a header holds only Latin-1; the UTF-8 name follows it.
    """
    name = "".join(c if c.isalnum() or c in " -_." else "_" for c in title)
    name = name.strip(" .")[:NAME_MAX] or "table"
    plain = "".join(c if c.isascii() else "_" for c in name)
    return f"attachment; filename=\"{plain}.csv\"; filename*=UTF-8''{quote(name)}.csv"


def choices_of(columns: list[TableColumn]) -> dict[str, dict[str, str]]:
    return {
        str(column.id): {choice["id"]: choice["name"] for choice in column.options["choices"]}
        for column in columns
        if column.kind in CHOICE_KINDS
    }


async def options_of(
    session: AsyncSession, user_id: UUID, table_id: UUID, view_id: UUID | None
) -> dict[str, Any]:
    """The options of the view the export follows, or none when no view is named."""
    if view_id is None:
        return {}
    view, _, _ = await find(session, TableView, view_id, user_id, "viewer")
    if view.table_id != table_id:
        raise HTTPException(422, NO_VIEW)
    return view.options


def query_of(body: ExportBody, options: dict[str, Any]) -> QueryBody:
    """The query of the export: what the body sends, else what the view keeps."""
    given = body.model_fields_set
    sort = (
        body.sort
        if "sort" in given
        else [
            SortBy(column=UUID(item["column"]), dir=item["dir"]) for item in options.get("sort", [])
        ]
    )
    filter_ = body.filter if "filter" in given else options.get("filter")
    return QueryBody(filter=filter_, sort=sort, search=body.search, limit=PAGE, zone=body.zone)


def shown_of(
    columns: list[TableColumn], options: dict[str, Any], body: ExportBody
) -> list[TableColumn]:
    """The columns a file has: in the view's order (then table order), without the hidden ones."""
    hidden = {
        str(item)
        for item in (
            body.hidden if "hidden" in body.model_fields_set else options.get("hidden", [])
        )
    }
    if str(columns[0].id) in hidden:
        raise HTTPException(422, NAME_HIDDEN)
    order = {str(item): place for place, item in enumerate(options.get("order", []))}
    ordered = sorted(
        columns, key=lambda c: (order.get(str(c.id), len(order)), c.position, str(c.id))
    )
    return [column for column in ordered if str(column.id) not in hidden]


def header_of(export: Export) -> bytes:
    """The byte order mark, then the titles of the columns shown."""
    titles = [[formula_safe(column.title) for column, _ in export.shown]]
    return "\ufeff".encode() + encode_rows(titles)


def line_of(export: Export, row: RowOut) -> list[str]:
    return [
        as_text(column, value_family, row.cells.get(str(column.id)), export.names, export.zone)
        for column, value_family in export.shown
    ]


async def read_page(session: AsyncSession, export: Export, cursor: Cursor) -> QueryOut:
    body = export.query.model_copy(update={"after": cursor})
    return await guarded(
        session,
        lambda: run(session, export.team_id, export.table_id, export.columns, body, export.zone),
    )


async def chunks(
    sessions: async_sessionmaker[AsyncSession], export: Export, first: QueryOut
) -> AsyncIterator[bytes]:
    """The header, then each batch of rows, each read in a session of its own."""
    yield header_of(export)
    page = first
    while True:
        yield encode_rows([line_of(export, row) for row in page.rows])
        if page.next is None:
            return
        async with sessions() as session:
            page = await read_page(session, export, page.next)


@router.post("/tables/{table_id}/export")
async def export_table(
    table_id: UUID, body: ExportBody, request: Request, user: CurrentUser, session: Session
) -> StreamingResponse:
    table, book, _ = await find(session, BookTable, table_id, user.id, "viewer")
    zone = zone_of(body.zone)
    options = await options_of(session, user.id, table_id, body.view)
    columns = await columns_of(session, table_id)
    shown = shown_of(columns, options, body)
    query = query_of(body, options)
    context = await context_for(session, table_id, zone)
    people = await people_of(session, book.team_id)
    export = Export(
        team_id=book.team_id,
        table_id=table_id,
        columns=columns,
        query=query,
        zone=zone,
        shown=[(column, family(column, context)) for column in shown],
        context=context,
        names=Names(people=people, choices=choices_of(columns)),
    )
    first = await guarded(
        session,
        lambda: run(session, book.team_id, table_id, columns, query, zone),
    )
    return StreamingResponse(
        chunks(request.app.state.sessions, export, first),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": disposition(table.title)},
    )

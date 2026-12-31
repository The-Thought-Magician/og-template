"""A public view: anyone with its link reads it, without an account.

It shows the columns its owner chose to share, in the view's order, without the hidden ones. A
person's name stands for a person (never a user id or an email address), a file is a count, and
a formula, lookup or rollup shows its values but never its text. A chart shows its summary only.
A search and a sort look in the public columns only, and the view's filter may name any column,
which the answer does not show.
"""

from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.boards.share import NO_STORE, Token, digest
from app.db import Session
from app.models import Book, BookTable, TableColumn, TableView, ViewLink
from app.tables.computed_kinds import COMPUTED
from app.tables.filters import TEXT_LIMIT
from app.tables.history import name_of, people_of
from app.tables.query import Cursor, QueryBody, guarded, run
from app.tables.shape import RowOut, columns_of
from app.tables.summary import GroupOut, SummaryBody, SummaryOut, run_summary
from app.tables.view_options import without

router = APIRouter(prefix="/api")

NO_VIEW = "That view does not exist."
ZONE = ZoneInfo("UTC")
PEOPLE = ("person", "created_by")


class SharedBody(BaseModel):
    token: Token
    search: str | None = Field(default=None, max_length=TEXT_LIMIT)
    after: Cursor | None = None


class SharedColumn(BaseModel):
    id: UUID
    title: str
    kind: str
    options: dict[str, Any]


class SharedView(BaseModel):
    title: str
    kind: str
    options: dict[str, Any]
    columns: list[SharedColumn]
    rows: list[RowOut]
    next: Cursor | None
    summary: SummaryOut | None


def public_column(column: TableColumn) -> SharedColumn:
    """A column as the public sees it. A formula, lookup or rollup keeps no options, so neither
    its text nor the columns it reads are shown. A link keeps none either: its options name a
    table of this book by its id."""
    hidden_options = column.kind in COMPUTED or column.kind == "link"
    options: dict[str, Any] = {} if hidden_options else dict(column.options)
    return SharedColumn(id=column.id, title=column.title, kind=column.kind, options=options)


def public_cell(column: TableColumn, value: object, names: dict[UUID, str | None]) -> object:
    """A cell as the public sees it: names for people and links, a count for files."""
    if value is None:
        return None
    if column.kind in PEOPLE:
        return name_of(names, UUID(str(value)))
    if column.kind == "file":
        return len(cast(list[object], value))
    if column.kind == "link":
        link = cast(dict[str, Any], value)
        rows = cast(list[dict[str, str]], link["rows"])
        return {"names": [item["name"] for item in rows], "total": link["total"]}
    return value


def public_sort(options: dict[str, Any], public: dict[str, TableColumn]) -> list[dict[str, Any]]:
    """The view's sort on public columns, without people: a page link would carry their ids."""
    return [
        item
        for item in options.get("sort", [])
        if item["column"] in public and public[item["column"]].kind not in PEOPLE
    ]


def public_key(column: TableColumn | None, key: object, people: dict[UUID, str | None]) -> object:
    """A group's key as the public sees it: a name for a person or a linked row, never an id.
    Two people with one name stay two groups, because the groups were made by id."""
    if column is None or key is None:
        return key
    if column.kind == "link":
        return {"name": cast(dict[str, str], key)["name"]}
    if column.kind in PEOPLE:
        return {"name": name_of(people, UUID(str(key)))}
    return key


def answer_options(options: dict[str, Any], public: set[str], every: set[str]) -> dict[str, Any]:
    """The view's options with nothing about a column that is not public: no filter, and no
    column the view only shows, sorts, groups or names that is kept private."""
    kept = {key: value for key, value in options.items() if key != "filter"}
    hidden = every - public
    shown = without(kept, hidden)
    for name in ("by", "date", "split", "column"):
        if shown.get(name) in hidden:
            del shown[name]
    return shown


def named_column(
    public: dict[str, TableColumn], options: dict[str, Any], name: str
) -> TableColumn | None:
    """The public column that the view names under `name`, or none when it names none."""
    key = options.get(name)
    return None if key is None else public.get(key)


async def chart_summary(
    session: AsyncSession,
    table_id: UUID,
    team_id: UUID,
    columns: list[TableColumn],
    public: dict[str, TableColumn],
    view: TableView,
    search: str | None,
) -> SummaryOut | None:
    """The chart's summary, or none when it groups or measures a column that is not public."""
    chart = view.options
    named = [chart.get(name) for name in ("by", "split", "column")]
    if any(item is not None and item not in public for item in named):
        return None
    body = SummaryBody.model_validate(
        {
            "filter": chart.get("filter"),
            "search": search,
            "by": chart.get("by"),
            "split": chart.get("split"),
            "step": chart.get("step"),
            "measures": [{"measure": chart["measure"], "column": chart.get("column")}],
        }
    )
    summary = await guarded(
        session,
        lambda: run_summary(session, team_id, table_id, columns, body, ZONE, public),
    )
    people = await people_of(session, team_id)
    groups = [
        GroupOut(
            key=public_key(named_column(public, chart, "by"), group.key, people),
            split=public_key(named_column(public, chart, "split"), group.split, people),
            values=group.values,
            count=group.count,
        )
        for group in summary.groups
    ]
    return summary.model_copy(update={"groups": groups})


@router.post("/shared/view")
async def show_shared_view(body: SharedBody, response: Response, session: Session) -> SharedView:
    response.headers.update(NO_STORE)
    found = (
        await session.execute(
            select(TableView, ViewLink.columns, BookTable.id, Book.team_id)
            .join(ViewLink, ViewLink.view_id == TableView.id)
            .join(BookTable, BookTable.id == TableView.table_id)
            .join(Book, Book.id == BookTable.book_id)
            .where(ViewLink.token_hash == digest(body.token), Book.archived_at.is_(None))
        )
    ).first()
    if found is None:
        # The same answer for an unknown link, a switched off one and an archived book.
        raise HTTPException(404, NO_VIEW, headers=NO_STORE)
    view, shared, table_id, team_id = found
    columns = await columns_of(session, table_id)
    by_id = {str(column.id): column for column in columns}
    hidden = set(view.options.get("hidden", []))
    visible = [by_id[item] for item in shared if item in by_id and item not in hidden]
    public = {str(column.id): column for column in visible}
    options = answer_options(view.options, set(public), set(by_id))
    if "sort" in options:
        options["sort"] = public_sort(view.options, public)
    if view.kind == "chart":
        summary = await chart_summary(
            session, table_id, team_id, columns, public, view, body.search
        )
        return SharedView(
            title=view.title,
            kind=view.kind,
            options=options,
            columns=[public_column(column) for column in visible],
            rows=[],
            next=None,
            summary=summary,
        )
    query = QueryBody.model_validate(
        {
            "filter": view.options.get("filter"),
            "sort": public_sort(view.options, public),
            "search": body.search,
            "after": body.after,
        }
    )
    page = await guarded(
        session,
        lambda: run(session, team_id, table_id, columns, query, ZONE, public),
    )
    names = await people_of(session, team_id)
    rows = [
        RowOut(
            id=row.id,
            cells={
                key: public_cell(column, row.cells.get(key), names)
                for key, column in public.items()
            },
        )
        for row in page.rows
    ]
    return SharedView(
        title=view.title,
        kind=view.kind,
        options=options,
        columns=[public_column(column) for column in visible],
        rows=rows,
        next=page.next,
        summary=None,
    )

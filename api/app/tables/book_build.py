"""Builds a plan into a book one piece at a time: each table, column, rows, view and form is written
in a savepoint of its own. A piece that fails is left out and named in `left_out`, and the others
are kept.

With `record`, each saved piece is kept in the book's action in the same commit, so a build that
is stopped keeps what it made and can be undone. Without it, nothing is committed: a trial that
the caller rolls back.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypeVar, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AppSettings
from app.inputs import TITLE_LENGTH
from app.models import (
    Base,
    Book,
    BookAction,
    BookTable,
    TableColumn,
    TableForm,
    TableRow,
    TableView,
)
from app.order import end_of
from app.tables.book_make import (
    computed_column,
    plain_column,
    titles_of,
    view_refs,
    write_forms,
    write_rows,
)
from app.tables.computed_kinds import COMPUTED
from app.tables.samples import SampleColumn, SampleForm, SampleTable
from app.tables.shape import context_for
from app.tables.view_options import settle_view
from app.tables.views_use import grid_view

TABLES = 8
COLUMNS = 20
VIEWS = 8
FORMS = 4
ROWS = 5
FIELDS = 20
Name = Annotated[str, Field(min_length=1, max_length=TITLE_LENGTH)]
ColumnKind = Literal[
    "text",
    "long_text",
    "number",
    "checkbox",
    "date",
    "choice",
    "choices",
    "person",
    "url",
    "email",
    "phone",
    "rating",
    "link",
    "formula",
    "lookup",
    "rollup",
]
ViewKind = Literal["grid", "board", "calendar", "gallery", "chart"]
T = TypeVar("T")


class PlanColumn(BaseModel):
    title: Name
    kind: ColumnKind
    options: dict[str, Any] = Field(default_factory=dict)


class PlanView(BaseModel):
    title: Name
    kind: ViewKind
    options: dict[str, Any] = Field(default_factory=dict)


class PlanTable(BaseModel):
    title: Name
    columns: list[PlanColumn] = Field(default_factory=list, max_length=COLUMNS)
    views: list[PlanView] = Field(default_factory=list, max_length=VIEWS)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=ROWS)


class PlanField(BaseModel):
    column: Name
    label: Name
    help: str = Field(default="", max_length=500)
    required: bool = False


class PlanForm(BaseModel):
    table: Name
    title: Name
    about: str = Field(default="", max_length=500)
    fields: list[PlanField] = Field(min_length=1, max_length=FIELDS)


class Plan(BaseModel):
    """What the model answers for a new book."""

    title: Name
    tables: list[PlanTable] = Field(min_length=1, max_length=TABLES)
    forms: list[PlanForm] = Field(default_factory=list, max_length=FORMS)


class RemovedColumn(BaseModel):
    table: Name
    column: Name


class ChangedColumn(BaseModel):
    table: Name
    column: Name
    kind: ColumnKind
    options: dict[str, Any] | None = None


class RemovedRows(BaseModel):
    """The rows of a table that a filter in the query's shape keeps."""

    table: Name
    filter: object


class ChangePlan(BaseModel):
    """What the model answers for a change to a book: tables and forms to add, or columns, rows
    and tables to remove, and columns to change the kind of. Tables that already exist get the
    columns, rows and views listed here."""

    tables: list[PlanTable] = Field(default_factory=list, max_length=TABLES)
    forms: list[PlanForm] = Field(default_factory=list, max_length=FORMS)
    remove_tables: list[Name] = Field(default_factory=list, max_length=TABLES)
    remove_columns: list[RemovedColumn] = Field(default_factory=list, max_length=COLUMNS)
    remove_rows: list[RemovedRows] = Field(default_factory=list, max_length=TABLES)
    change_columns: list[ChangedColumn] = Field(default_factory=list, max_length=COLUMNS)


@dataclass(frozen=True)
class Piece:
    event: str
    data: dict[str, Any]


@dataclass
class Made:
    book: str | None = None
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    views: list[str] = field(default_factory=list)
    forms: list[str] = field(default_factory=list)
    rows: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "book": self.book,
            "tables": self.tables,
            "columns": self.columns,
            "views": self.views,
            "forms": self.forms,
            "rows": self.rows,
        }


def phrase(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def sentence(made: Made) -> str:
    counts = [
        (len(made.tables), "table"),
        (len(made.columns), "column"),
        (len(made.views), "view"),
        (len(made.forms), "form"),
        (len(made.rows), "row"),
    ]
    parts = [phrase(count, word) for count, word in counts if count]
    return f"Made {', '.join(parts)}." if parts else "Made a book."


def reason(error: Exception) -> str:
    """The sentence a person sees for a failed piece. Database errors are not shown."""
    if isinstance(error, HTTPException):
        return str(error.detail)
    if isinstance(error, KeyError):
        return f"{error.args[0]} is missing here."
    if isinstance(error, SQLAlchemyError):
        return "The database did not keep it."
    return str(error)


async def counts_of(session: AsyncSession, book_id: UUID) -> dict[str, int]:
    """How many tables, columns, views, forms and rows the book holds now."""
    in_book = select(BookTable.id).where(BookTable.book_id == book_id)

    async def count(model: type[Base], where: ColumnElement[bool]) -> int:
        return await session.scalar(select(func.count()).select_from(model).where(where)) or 0

    return {
        "tables": await count(BookTable, BookTable.book_id == book_id),
        "columns": await count(TableColumn, TableColumn.table_id.in_(in_book)),
        "views": await count(TableView, TableView.table_id.in_(in_book)),
        "forms": await count(TableForm, TableForm.table_id.in_(in_book)),
        "rows": await count(TableRow, TableRow.table_id.in_(in_book)),
    }


async def names_of(session: AsyncSession, made: Made) -> dict[str, str]:
    """The title of each table, column, view and form that a change made, as they stand now."""
    ids = [*made.tables, *made.columns, *made.views, *made.forms]
    names: dict[str, str] = {}
    for model in (BookTable, TableColumn, TableView, TableForm):
        found = await session.execute(select(model.id, model.title).where(model.id.in_(ids)))
        names.update({str(row_id): title for row_id, title in found.all()})
    return names


async def table_for(
    session: AsyncSession, book_id: UUID, spec: PlanTable
) -> tuple[BookTable, bool]:
    """The table of the book with this title, or a new one with its grid view. The flag says
    whether it is new."""
    found = await session.scalar(
        select(BookTable).where(BookTable.book_id == book_id, BookTable.title == spec.title)
    )
    if found is not None:
        return found, False
    if not spec.columns:
        raise ValueError("A new table needs at least one column.")
    table = BookTable(
        book_id=book_id,
        title=spec.title,
        position=await end_of(session, BookTable, BookTable.book_id == book_id),
    )
    session.add(table)
    await session.flush()
    session.add(grid_view(table.id, 1))
    await session.flush()
    return table, True


async def add_view(
    session: AsyncSession, team_id: UUID, table_id: UUID, spec: PlanView
) -> TableView:
    by_title = await titles_of(session, table_id)
    ctx = await context_for(session, table_id)
    options = await settle_view(
        session,
        team_id,
        ctx,
        table_id,
        spec.kind,
        view_refs(spec.options, by_title),
    )
    view = TableView(
        id=uuid4(),
        table_id=table_id,
        title=spec.title,
        kind=spec.kind,
        options=options,
        position=await end_of(session, TableView, TableView.table_id == table_id),
    )
    session.add(view)
    await session.flush()
    return view


def column_ids(column: TableColumn) -> list[str]:
    """The column, and the partner that a link keeps in the other table."""
    if column.kind == "link":
        return [str(column.id), str(column.options["partner"])]
    return [str(column.id)]


class Run:
    """One build: what it has made, what it left out, and the book's action once it has one."""

    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        team_id: UUID,
        user_id: UUID,
        record: bool,
    ) -> None:
        self.session = session
        self.settings = settings
        self.team_id = team_id
        self.user_id = user_id
        self.record = record
        self.book: Book | None = None
        self.action: BookAction | None = None
        self.made = Made()
        self.left_out: list[str] = []

    async def attempt(
        self,
        label: str,
        work: Callable[..., Awaitable[T]],
        *args: object,
        **kwargs: object,
    ) -> T | None:
        """Runs one piece in a savepoint. A piece that fails is rolled back and named."""
        try:
            async with self.session.begin_nested():
                return await work(*args, **kwargs)
        except (HTTPException, LookupError, ValueError, SQLAlchemyError) as error:
            self.left_out.append(f"{label}: {reason(error)}")
            return None

    async def keep(self) -> None:
        """Records what is made so far, in the same commit as the piece just saved."""
        if not self.record or self.book is None:
            return
        if self.action is None:
            self.action = BookAction(
                book_id=self.book.id,
                user_id=self.user_id,
                what="",
                state="done",
                made={},
                plan={},
            )
            self.session.add(self.action)
        self.action.what = sentence(self.made)
        self.action.made = {
            **self.made.as_dict(),
            "names": await names_of(self.session, self.made),
            "after": await counts_of(self.session, self.book.id),
        }
        await self.session.commit()


async def build(
    session: AsyncSession,
    settings: AppSettings,
    *,
    team_id: UUID,
    user_id: UUID,
    book: Book | None,
    title: str,
    colour: str,
    tables: list[PlanTable],
    forms: list[PlanForm],
    record: bool,
    sample: bool,
) -> AsyncIterator[Piece]:
    """Writes the plan piece by piece and yields each piece once it is saved. The last piece is
    `done`, with the sentences of what was left out. A new book is made when `book` is None."""
    run = Run(session, settings, team_id, user_id, record)
    if book is None:
        book = Book(team_id=team_id, title=title, colour=colour)
        session.add(book)
        await session.flush()
        run.made.book = str(book.id)
        run.book = book
        await run.keep()
        yield Piece("title", {"id": str(book.id), "title": title})
    run.book = book
    placed: list[tuple[BookTable, PlanTable]] = []
    names: set[str] = set()
    for spec in tables:
        if spec.title.casefold() in names:
            run.left_out.append(f"Table {spec.title}: its title is used twice.")
            continue
        names.add(spec.title.casefold())
        found = await run.attempt(f"Table {spec.title}", table_for, session, book.id, spec)
        if found is None:
            continue
        table, new = found
        placed.append((table, spec))
        if new:
            run.made.tables.append(str(table.id))
            await run.keep()
            yield Piece("table", {"id": str(table.id), "title": table.title})
    for table, spec in placed:
        for column in spec.columns:
            if column.kind in COMPUTED:
                continue
            added = await run.attempt(
                f"Column {column.title}",
                plain_column,
                session,
                table,
                cast(SampleColumn, column.model_dump()),
            )
            if added is None:
                continue
            run.made.columns.extend(column_ids(added))
            await run.keep()
            yield Piece(
                "column",
                {
                    "id": str(added.id),
                    "ids": column_ids(added),
                    "table": str(table.id),
                    "title": added.title,
                    "kind": added.kind,
                },
            )
    for table, spec in placed:
        for column in spec.columns:
            if column.kind not in COMPUTED:
                continue
            added = await run.attempt(
                f"Column {column.title}",
                computed_column,
                session,
                table,
                cast(SampleColumn, column.model_dump()),
            )
            if added is None:
                continue
            run.made.columns.extend(column_ids(added))
            await run.keep()
            yield Piece(
                "column",
                {
                    "id": str(added.id),
                    "ids": column_ids(added),
                    "table": str(table.id),
                    "title": added.title,
                    "kind": added.kind,
                },
            )
    with_rows = [(table, spec) for table, spec in placed if spec.rows]
    if with_rows:
        written = await run.attempt(
            "Rows",
            write_rows,
            session,
            team_id,
            user_id,
            settings,
            [(table, cast(SampleTable, spec.model_dump())) for table, spec in with_rows],
            sample=sample,
        )
        if written is not None:
            made_by_table, skipped = written
            run.left_out.extend(skipped)
            pieces: list[Piece] = []
            for (table, _), ids in zip(with_rows, made_by_table, strict=True):
                chunk = [str(row) for row in ids]
                run.made.rows.extend(chunk)
                pieces.append(
                    Piece("rows", {"table": str(table.id), "count": len(chunk), "ids": chunk})
                )
            await run.keep()
            for piece in pieces:
                yield piece
    for table, spec in placed:
        for view in spec.views:
            added_view = await run.attempt(
                f"View {view.title}", add_view, session, team_id, table.id, view
            )
            if added_view is None:
                continue
            run.made.views.append(str(added_view.id))
            await run.keep()
            yield Piece(
                "view",
                {
                    "id": str(added_view.id),
                    "table": str(table.id),
                    "title": view.title,
                    "kind": view.kind,
                },
            )
    for form in forms:
        made_forms = await run.attempt(
            f"Form {form.title}",
            write_forms,
            session,
            book.id,
            [cast(SampleForm, form.model_dump())],
        )
        if made_forms is None:
            continue
        run.made.forms.extend(str(form_id) for form_id in made_forms)
        await run.keep()
        yield Piece("form", {"id": str(made_forms[0]), "title": form.title})
    yield Piece("done", {"book": str(book.id), "left_out": run.left_out})


async def left_out_of(
    session: AsyncSession,
    settings: AppSettings,
    *,
    team_id: UUID,
    user_id: UUID,
    book: Book | None,
    title: str,
    colour: str,
    tables: list[PlanTable],
    forms: list[PlanForm],
    sample: bool,
) -> list[str]:
    """What the plan would leave out, with nothing kept: the savepoint is rolled back."""
    savepoint = await session.begin_nested()
    try:
        left: list[str] = []
        async for piece in build(
            session,
            settings,
            team_id=team_id,
            user_id=user_id,
            book=book,
            title=title,
            colour=colour,
            tables=tables,
            forms=forms,
            record=False,
            sample=sample,
        ):
            if piece.event == "done":
                left = piece.data["left_out"]
        return left
    finally:
        await savepoint.rollback()

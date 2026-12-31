"""Books: a team's top level, with the first table of each new book and the book page."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.db import Session
from app.inputs import Colour, Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, TableColumn, TableRow, TeamMember, User
from app.tables.book_copy import copy_book
from app.tables.book_make import make_book
from app.tables.columns import ColumnOut, out
from app.tables.kinds import settle
from app.tables.rows import rows_room
from app.tables.samples import OURS
from app.tables.shape import context_of
from app.tables.views import ViewOut, views_in_book
from app.tables.views_use import grid_view
from app.teams import Person, find_team

router = APIRouter(prefix="/api")

BOOKS_PER_TEAM = 100
TEMPLATES_PER_TEAM = 50
NO_TEMPLATE = "That template does not exist."
FIRST_COLUMNS: list[tuple[str, str, dict[str, Any]]] = [
    ("Name", "text", {}),
    ("Notes", "long_text", {}),
    (
        "Status",
        "choice",
        {
            "choices": [
                {"name": "To do", "colour": "grey"},
                {"name": "Doing", "colour": "yellow"},
                {"name": "Done", "colour": "green"},
            ]
        },
    ),
]
FIRST_ROWS = 3


class NewBook(BaseModel):
    title: Title
    colour: Colour
    # One of our keys, or the id of a template of the same team.
    template: str | None = None


class BookChange(BaseModel):
    title: Title | None = None
    colour: Colour | None = None
    archived: bool | None = None


class BookSummary(BaseModel):
    id: UUID
    title: str
    colour: str
    archived: bool


class TableOut(BaseModel):
    id: UUID
    title: str
    rows: int
    columns: list[ColumnOut]
    views: list[ViewOut]


class OurBookTemplate(BaseModel):
    key: str
    title: str
    about: str


class BookTemplates(BaseModel):
    ours: list[OurBookTemplate]
    team: list[BookSummary]


class TemplateIn(BaseModel):
    # Whether the rows are kept with the tables, or only the tables and their views and forms.
    rows: bool = False


class Shown(BookSummary):
    team_id: UUID
    role: str
    people: list[Person]
    # The example rows the AI made, that "Remove the samples" removes.
    samples: int
    tables: list[TableOut]


def summary(book: Book) -> BookSummary:
    return BookSummary(
        id=book.id,
        title=book.title,
        colour=book.colour,
        archived=book.archived_at is not None,
    )


async def build_book(
    session: Session, team_id: UUID, user_id: UUID, body: NewBook, rows: int
) -> Book:
    """A book with one table, its three columns and `rows` empty rows. Call with the team locked."""
    book = Book(team_id=team_id, title=body.title, colour=body.colour)
    session.add(book)
    await session.flush()
    table = BookTable(book_id=book.id, title="Table 1", position=1)
    session.add(table)
    await session.flush()
    session.add(grid_view(table.id, 1))
    session.add_all(
        TableColumn(
            table_id=table.id,
            title=title,
            kind=kind,
            options=settle(kind, options),
            position=position,
        )
        for position, (title, kind, options) in enumerate(FIRST_COLUMNS, 1)
    )
    session.add_all(
        TableRow(table_id=table.id, cells={}, position=position, created_by=user_id)
        for position in range(1, rows + 1)
    )
    return book


@router.get("/teams/{team_id}/books")
async def list_books(team_id: UUID, user: CurrentUser, session: Session) -> list[BookSummary]:
    await find_team(session, team_id, user.id, "viewer")
    books = await session.scalars(
        select(Book)
        .where(Book.team_id == team_id, Book.is_template.is_(False))
        .order_by(Book.created_at, Book.id)
    )
    return [summary(book) for book in books]


@router.get("/teams/{team_id}/book-templates")
async def list_book_templates(team_id: UUID, user: CurrentUser, session: Session) -> BookTemplates:
    await find_team(session, team_id, user.id, "viewer")
    kept = await session.scalars(
        select(Book)
        .where(Book.team_id == team_id, Book.is_template.is_(True))
        .order_by(Book.created_at, Book.id)
    )
    return BookTemplates(
        ours=[
            OurBookTemplate(key=sample["key"], title=sample["title"], about=sample["about"])
            for sample in OURS
        ],
        team=[summary(book) for book in kept],
    )


async def team_template(session: AsyncSession, team_id: UUID, text: str) -> Book:
    """A template of the team, locked for the copy. Call with the team locked."""
    try:
        wanted = UUID(text)
    except ValueError:
        raise HTTPException(422, NO_TEMPLATE) from None
    found = await session.scalar(
        select(Book)
        .where(Book.id == wanted, Book.team_id == team_id, Book.is_template.is_(True))
        .with_for_update()
    )
    if found is None:
        raise HTTPException(422, NO_TEMPLATE)
    return found


async def from_template(
    session: AsyncSession, settings: AppSettings, team_id: UUID, user_id: UUID, body: NewBook
) -> Book:
    """A book made from one of ours, or copied from a template of the team. Call with the team
    locked."""
    sample = next((row for row in OURS if row["key"] == body.template), None)
    if sample is not None:
        return await make_book(session, settings, team_id, user_id, body.title, body.colour, sample)
    source = await team_template(session, team_id, str(body.template))
    return await copy_book(
        session, settings, source, team_id, body.title, body.colour, rows=True, template=False
    )


async def books_held(session: AsyncSession, team_id: UUID, *, template: bool) -> int:
    """How many books, or how many templates, a team holds. The book limit and the template limit
    both count with it, so a book made by a CSV file counts the same as one made by a route."""
    held = await session.scalar(
        select(func.count()).where(Book.team_id == team_id, Book.is_template.is_(template))
    )
    return held or 0


@router.post("/teams/{team_id}/books", status_code=201)
async def create_book(
    team_id: UUID,
    body: NewBook,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> BookSummary:
    await find_team(session, team_id, user.id, "member", lock=True)
    if await books_held(session, team_id, template=False) >= BOOKS_PER_TEAM:
        raise HTTPException(409, f"A team holds {BOOKS_PER_TEAM} books.")
    if body.template is not None:
        book = await from_template(session, settings, team_id, user.id, body)
    else:
        room = await rows_room(session, team_id, settings)
        rows = FIRST_ROWS if room is None else min(FIRST_ROWS, room)
        book = await build_book(session, team_id, user.id, body, rows)
    await session.commit()
    tell(team_id, book.id)
    return summary(book)


@router.get("/books/{book_id}")
async def show_book(book_id: UUID, user: CurrentUser, session: Session) -> Shown:
    book, _, role = await find(session, Book, book_id, user.id, "viewer")
    people = await session.execute(
        select(User.id, User.name, User.email, TeamMember.role)
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == book.team_id)
        .order_by(TeamMember.created_at, User.email)
    )
    tables = list(
        await session.scalars(
            select(BookTable)
            .where(BookTable.book_id == book_id)
            .order_by(BookTable.position, BookTable.id)
        )
    )
    in_book = select(BookTable.id).where(BookTable.book_id == book_id)
    columns = await session.scalars(
        select(TableColumn)
        .where(TableColumn.table_id.in_(in_book))
        .order_by(TableColumn.position, TableColumn.id)
    )
    rows = await session.execute(
        select(TableRow.table_id, func.count())
        .where(TableRow.table_id.in_(in_book))
        .group_by(TableRow.table_id)
    )
    counts = {table_id: count for table_id, count in rows}
    views = await views_in_book(session, book_id)
    samples = await session.scalar(
        select(func.count()).where(TableRow.table_id.in_(in_book), TableRow.sample.is_(True))
    )
    by_table: dict[UUID, list[ColumnOut]] = {table.id: [] for table in tables}
    loaded = list(columns)
    context = context_of(loaded)
    for column in loaded:
        by_table[column.table_id].append(out(column, context))
    return Shown(
        **summary(book).model_dump(),
        team_id=book.team_id,
        role=role,
        people=[
            Person(user_id=id, name=name, email=email, role=theirs)
            for id, name, email, theirs in people
        ],
        samples=samples or 0,
        tables=[
            TableOut(
                id=table.id,
                title=table.title,
                rows=counts.get(table.id, 0),
                columns=by_table[table.id],
                views=views.get(table.id, []),
            )
            for table in tables
        ],
    )


@router.post("/books/{book_id}", status_code=204)
async def change_book(
    book_id: UUID, body: BookChange, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    book, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    if body.title is not None:
        book.title = body.title
    if body.colour is not None:
        book.colour = body.colour
    if body.archived is not None and body.archived != (book.archived_at is not None):
        book.archived_at = datetime.now(UTC) if body.archived else None
    team_id = book.team_id
    await session.commit()
    tell(team_id, book.id)


@router.delete("/books/{book_id}", status_code=204)
async def delete_book(book_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    book, _, _ = await find(session, Book, book_id, user.id, "owner", lock=True)
    team_id = book.team_id
    await session.delete(book)
    await session.commit()
    tell(team_id, book_id)


@router.post("/books/{book_id}/template", status_code=201)
async def save_book_template(
    book_id: UUID,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
    body: TemplateIn | None = None,
) -> BookSummary:
    source, _, _ = await find(session, Book, book_id, user.id, "member")
    await find_team(session, source.team_id, user.id, "member", lock=True)
    source, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    if await books_held(session, source.team_id, template=True) >= TEMPLATES_PER_TEAM:
        raise HTTPException(409, f"A team holds {TEMPLATES_PER_TEAM} templates. Delete some first.")
    template = await copy_book(
        session,
        settings,
        source,
        source.team_id,
        source.title,
        source.colour,
        rows=body is not None and body.rows,
        template=True,
    )
    await session.commit()
    tell(source.team_id, template.id)
    return summary(template)

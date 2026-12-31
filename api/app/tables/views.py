"""Saved views of a table: the ways of looking at its rows, kept with the table.

A view's kind does not change. Its options are checked against the table's columns on every
save, and against the columns after any change to them (see views_use).
"""

from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import TITLE_LENGTH, Title
from app.live_changes import BookTeller
from app.models import BookTable, TableView, ViewLink
from app.order import end_of, place
from app.tables.shape import context_for
from app.tables.tables import Before
from app.tables.view_options import settle_view

router = APIRouter(prefix="/api")

VIEWS_PER_TABLE = 50
COPY_SUFFIX = " copy"
LAST_VIEW = "A table keeps at least one view."


class NewView(BaseModel):
    title: Title
    kind: Literal["grid", "board", "calendar", "gallery", "chart"]
    options: dict[str, Any] = Field(default_factory=dict)


class ViewChange(BaseModel):
    title: Title | None = None
    options: dict[str, Any] | None = None


class ViewOut(BaseModel):
    id: UUID
    title: str
    kind: str
    options: dict[str, Any]
    # The columns of the view's public link, or null when the view is not shared.
    shared: list[str] | None = None


def out(view: TableView, shared: list[str] | None = None) -> ViewOut:
    return ViewOut(
        id=view.id, title=view.title, kind=view.kind, options=view.options, shared=shared
    )


async def count_views(session: AsyncSession, table_id: UUID) -> int:
    held = await session.scalar(
        select(func.count()).select_from(TableView).where(TableView.table_id == table_id)
    )
    return held or 0


async def views_in_book(session: AsyncSession, book_id: UUID) -> dict[UUID, list[ViewOut]]:
    """The views of every table of a book, in one query, each table's in its order."""
    found = await session.execute(
        select(TableView, ViewLink.columns)
        .join(BookTable, BookTable.id == TableView.table_id)
        .outerjoin(ViewLink, ViewLink.view_id == TableView.id)
        .where(BookTable.book_id == book_id)
        .order_by(TableView.position, TableView.id)
    )
    shown: dict[UUID, list[ViewOut]] = {}
    for view, shared in found:
        shown.setdefault(view.table_id, []).append(out(view, shared))
    return shown


@router.post("/tables/{table_id}/views", status_code=201)
async def add_view(
    table_id: UUID, body: NewView, user: CurrentUser, session: Session, tell: BookTeller
) -> ViewOut:
    _, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    if await count_views(session, table_id) >= VIEWS_PER_TABLE:
        raise HTTPException(409, f"A table holds {VIEWS_PER_TABLE} views.")
    ctx = await context_for(session, table_id)
    options = await settle_view(session, book.team_id, ctx, table_id, body.kind, body.options)
    view = TableView(
        id=uuid4(),
        table_id=table_id,
        title=body.title,
        kind=body.kind,
        options=options,
        position=await end_of(session, TableView, TableView.table_id == table_id),
    )
    session.add(view)
    await session.commit()
    tell(book.team_id, book.id)
    return out(view)


@router.post("/views/{view_id}", status_code=204)
async def change_view(
    view_id: UUID, body: ViewChange, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    view, book, _ = await find(session, TableView, view_id, user.id, "member", lock=True)
    if body.title is not None:
        view.title = body.title
    if body.options is not None:
        ctx = await context_for(session, view.table_id)
        view.options = await settle_view(
            session, book.team_id, ctx, view.table_id, view.kind, body.options
        )
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/views/{view_id}/move", status_code=204)
async def move_view(
    view_id: UUID, body: Before, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    view, book, _ = await find(session, TableView, view_id, user.id, "member", lock=True)
    await place(session, TableView, TableView.table_id == view.table_id, view.id, body.before)
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/views/{view_id}/copy", status_code=201)
async def copy_view(
    view_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> ViewOut:
    view, book, _ = await find(session, TableView, view_id, user.id, "member", lock=True)
    if await count_views(session, view.table_id) >= VIEWS_PER_TABLE:
        raise HTTPException(409, f"A table holds {VIEWS_PER_TABLE} views.")
    copy = TableView(
        id=uuid4(),
        table_id=view.table_id,
        title=f"{view.title}{COPY_SUFFIX}"[:TITLE_LENGTH],
        kind=view.kind,
        options=dict(view.options),
        position=await end_of(session, TableView, TableView.table_id == view.table_id),
    )
    session.add(copy)
    await session.commit()
    tell(book.team_id, book.id)
    return out(copy)


@router.delete("/views/{view_id}", status_code=204)
async def remove_view(view_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    view, book, _ = await find(session, TableView, view_id, user.id, "member", lock=True)
    if await count_views(session, view.table_id) <= 1:
        raise HTTPException(409, LAST_VIEW)
    await session.delete(view)
    await session.commit()
    tell(book.team_id, book.id)

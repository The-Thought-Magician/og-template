"""Public links of a view: an owner makes, replaces or stops one. Anyone with the link reads the
view (see shared_views). The token follows the rules of the board link (see boards/share.py).

A new link shows the columns the view shows now. Later columns are not public until the owner
chooses them (see share_columns).
"""

import secrets
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.share import TOKEN_BYTES, digest
from app.config import AppSettings
from app.db import Session
from app.live_changes import BookTeller
from app.models import TableView, ViewLink
from app.tables.columns import COLUMNS_PER_TABLE
from app.tables.shape import columns_of
from app.tables.view_options import in_view

router = APIRouter(prefix="/api")

NOT_SHARED = "Share the view before you choose its columns."
UNKNOWN_COLUMNS = "Pick columns of this table, each once."


class ViewLinkOut(BaseModel):
    link: str


class SharedColumns(BaseModel):
    columns: list[UUID] = Field(max_length=COLUMNS_PER_TABLE)


async def shown_now(session: AsyncSession, view: TableView) -> list[str]:
    """The ids of the columns the view shows, in its order."""
    columns = await columns_of(session, view.table_id)
    shown = in_view(columns, view.options.get("hidden", []), view.options.get("order", []))
    return [str(column.id) for column in shown]


@router.post("/views/{view_id}/share", status_code=201)
async def make_link(
    view_id: UUID, user: CurrentUser, session: Session, settings: AppSettings, tell: BookTeller
) -> ViewLinkOut:
    view, book, _ = await find(session, TableView, view_id, user.id, "owner", lock=True)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    await session.execute(delete(ViewLink).where(ViewLink.view_id == view.id))
    session.add(
        ViewLink(
            view_id=view.id,
            token_hash=digest(token),
            columns=await shown_now(session, view),
        )
    )
    await session.commit()
    tell(book.team_id, book.id)
    return ViewLinkOut(link=f"{settings.web_origin}/shared/view#token={token}")


@router.delete("/views/{view_id}/share", status_code=204)
async def stop_link(view_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    view, book, _ = await find(session, TableView, view_id, user.id, "owner", lock=True)
    await session.execute(delete(ViewLink).where(ViewLink.view_id == view.id))
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/views/{view_id}/share/columns", status_code=204)
async def share_columns(
    view_id: UUID, body: SharedColumns, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    view, book, _ = await find(session, TableView, view_id, user.id, "owner", lock=True)
    link = await session.get(ViewLink, view.id)
    if link is None:
        raise HTTPException(409, NOT_SHARED)
    named = [str(item) for item in body.columns]
    own = {str(column.id) for column in await columns_of(session, view.table_id)}
    if len(set(named)) != len(named) or not own.issuperset(named):
        raise HTTPException(422, UNKNOWN_COLUMNS)
    link.columns = named
    await session.commit()
    tell(book.team_id, book.id)

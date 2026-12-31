"""Presence: which cell or card each person of a team is on, shown live to the team's members.

Nothing is stored. A person sends where they are about every two seconds, and the server passes it
on to each member of the team, with the person's name and the ids of the place. No cell or card
value is ever sent. Off until REALTIME_PROVIDER is set, as live updates are.
"""

from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import Board, Book, Card, TableColumn, TableRow, TeamMember

router = APIRouter(prefix="/api")


class Place(BaseModel):
    """Where a person is. A book place may name a row, and a column only with its row; `editing`
    needs both. A board place may name a card and nothing else."""

    kind: Literal["book", "board"]
    id: UUID
    row: UUID | None = None
    column: UUID | None = None
    card: UUID | None = None
    editing: bool = False

    @model_validator(mode="after")
    def fits_its_kind(self) -> Self:
        if self.kind == "book" and self.card is not None:
            raise ValueError("A book has no cards.")
        if self.kind == "board" and (
            self.row is not None or self.column is not None or self.editing
        ):
            raise ValueError("A board has no rows or cells.")
        if self.column is not None and self.row is None:
            raise ValueError("A column needs its row.")
        if self.editing and (self.row is None or self.column is None):
            raise ValueError("Only a cell can be edited.")
        return self


def id_text(value: UUID | None) -> str:
    return "" if value is None else str(value)


async def checked(session: AsyncSession, place: Place, user_id: UUID) -> Book | Board:
    """The book or board of the place, which the person must see. Each id in it must be on it."""
    if place.kind == "book":
        box: Book | Board
        box, _, _ = await find(session, Book, place.id, user_id, "viewer")
    else:
        box, _, _ = await find(session, Board, place.id, user_id, "viewer")
    if place.row is not None:
        _, row_box, _ = await find(session, TableRow, place.row, user_id, "viewer")
        if row_box.id != box.id:
            raise HTTPException(404, "That row does not exist.")
    if place.column is not None:
        _, column_box, _ = await find(session, TableColumn, place.column, user_id, "viewer")
        if column_box.id != box.id:
            raise HTTPException(404, "That column does not exist.")
    if place.card is not None:
        _, card_box, _ = await find(session, Card, place.card, user_id, "viewer")
        if card_box.id != box.id:
            raise HTTPException(404, "That card does not exist.")
    return box


@router.post("/presence", status_code=204)
async def present(place: Place, request: Request, user: CurrentUser, session: Session) -> None:
    # A message past the person's limit is dropped before anything is read: no error, nothing sent.
    if not request.app.state.presence_limit.take(str(user.id)):
        return
    box = await checked(session, place, user.id)
    members = list(
        await session.scalars(select(TeamMember.user_id).where(TeamMember.team_id == box.team_id))
    )
    data = {
        "kind": "presence",
        "id": str(user.id),
        "name": user.name or "Someone",
        "place": place.kind,
        "box": str(place.id),
        "row": id_text(place.row),
        "column": id_text(place.column),
        "card": id_text(place.card),
        "editing": "1" if place.editing else "0",
        "time": datetime.now(UTC).isoformat(),
    }
    await request.app.state.live.present(members, data)

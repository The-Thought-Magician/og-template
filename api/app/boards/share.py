"""Share links: an owner makes or stops one. Anyone with the link reads the board."""

import hashlib
import secrets
from collections import defaultdict
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import AfterValidator, BaseModel, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.cards import ATTACHED
from app.boards.fields import storable
from app.boards.updates import Teller
from app.config import AppSettings
from app.db import Session
from app.models import (
    Board,
    BoardLabel,
    BoardList,
    Card,
    CardComment,
    CardFile,
    CardLabel,
    CardLink,
    CardPerson,
    Checklist,
    ChecklistItem,
    File,
    TeamMember,
    User,
)

router = APIRouter(prefix="/api")

TOKEN_BYTES = 32
TOKEN_LENGTH = 200
NO_BOARD = "That board does not exist."
NOT_SHARED = "A template cannot be shared."
NO_STORE = {"Cache-Control": "no-store"}
NO_NAME = "Team member"
FORMER = "Former member"

Token = Annotated[str, StringConstraints(max_length=TOKEN_LENGTH), AfterValidator(storable)]


class Opening(BaseModel):
    token: Token


class ShareLink(BaseModel):
    link: str


class SharedList(BaseModel):
    id: UUID
    title: str


class SharedLabel(BaseModel):
    id: UUID
    name: str
    colour: str


class SharedItem(BaseModel):
    text: str
    done: bool


class SharedChecklist(BaseModel):
    title: str
    items: list[SharedItem]


class SharedComment(BaseModel):
    name: str
    text: str
    created_at: datetime


class SharedUrl(BaseModel):
    name: str
    url: str


class SharedCard(BaseModel):
    id: UUID
    list_id: UUID
    title: str
    description: str
    due_at: datetime | None
    due_done: bool
    label_ids: list[UUID]
    people: list[str]
    checklists: list[SharedChecklist]
    comments: list[SharedComment]
    links: list[SharedUrl]
    files: int


class SharedBoard(BaseModel):
    title: str
    colour: str
    lists: list[SharedList]
    labels: list[SharedLabel]
    cards: list[SharedCard]


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/boards/{board_id}/share", status_code=201)
async def make_link(
    board_id: UUID,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> ShareLink:
    _, board, _ = await find(session, Board, board_id, user.id, "owner", lock=True)
    if board.is_template:
        raise HTTPException(409, NOT_SHARED)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    board.share_hash = digest(token)
    await session.commit()
    tell(board.team_id, board_id)
    return ShareLink(link=f"{settings.web_origin}/shared#token={token}")


@router.delete("/boards/{board_id}/share", status_code=204)
async def stop_link(board_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    _, board, _ = await find(session, Board, board_id, user.id, "owner", lock=True)
    board.share_hash = None
    await session.commit()
    tell(board.team_id, board_id)


@router.post("/shared")
async def show_shared(body: Opening, response: Response, session: Session) -> SharedBoard:
    response.headers.update(NO_STORE)
    board = await session.scalar(
        select(Board).where(Board.share_hash == digest(body.token), Board.archived_at.is_(None))
    )
    if board is None:
        # The same answer for an unknown link, a switched off one and an archived board.
        raise HTTPException(404, NO_BOARD, headers=NO_STORE)
    return await read_board(session, board)


async def read_board(session: AsyncSession, board: Board) -> SharedBoard:
    """Every query takes the whole board at once, so the count does not grow with its size."""
    lists = await session.scalars(
        select(BoardList)
        .where(BoardList.board_id == board.id, BoardList.archived_at.is_(None))
        .order_by(BoardList.position, BoardList.id)
    )
    labels = await session.scalars(
        select(BoardLabel)
        .where(BoardLabel.board_id == board.id)
        .order_by(BoardLabel.created_at, BoardLabel.id)
    )
    # Names are read for the people of this team only. Anyone who left is a former member.
    member_rows = await session.execute(
        select(TeamMember.user_id, User.name)
        .join(User, User.id == TeamMember.user_id)
        .where(TeamMember.team_id == board.team_id)
    )
    members = {user_id: name for user_id, name in member_rows}

    def named(user_id: UUID | None) -> str:
        if user_id is None or user_id not in members:
            return FORMER
        return members[user_id] or NO_NAME

    shown = [Card.board_id == board.id, Card.archived_at.is_(None), BoardList.archived_at.is_(None)]
    cards = list(
        await session.scalars(
            select(Card)
            .join(BoardList, BoardList.id == Card.list_id)
            .where(*shown)
            .order_by(BoardList.position, Card.position, Card.id)
        )
    )
    ids = select(Card.id).join(BoardList, BoardList.id == Card.list_id).where(*shown)
    label_rows = await session.execute(
        select(CardLabel.card_id, CardLabel.label_id).where(CardLabel.card_id.in_(ids))
    )
    people = await session.execute(
        select(CardPerson.card_id, CardPerson.user_id).where(CardPerson.card_id.in_(ids))
    )
    checklists = await session.scalars(
        select(Checklist)
        .where(Checklist.card_id.in_(ids))
        .order_by(Checklist.position, Checklist.id)
    )
    items = await session.scalars(
        select(ChecklistItem)
        .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
        .where(Checklist.card_id.in_(ids))
        .order_by(ChecklistItem.position, ChecklistItem.id)
    )
    comments = await session.scalars(
        select(CardComment)
        .where(CardComment.card_id.in_(ids))
        .order_by(CardComment.created_at, CardComment.id)
    )
    links = await session.scalars(
        select(CardLink).where(CardLink.card_id.in_(ids)).order_by(CardLink.created_at, CardLink.id)
    )
    files = await session.execute(
        select(CardFile.card_id, func.count())
        .join(File, File.id == CardFile.file_id)
        .where(CardFile.card_id.in_(ids), ATTACHED)
        .group_by(CardFile.card_id)
    )

    labels_of: dict[UUID, list[UUID]] = defaultdict(list)
    for card_id, label_id in label_rows:
        labels_of[card_id].append(label_id)
    names_of: dict[UUID, list[str]] = defaultdict(list)
    for card_id, user_id in people:
        names_of[card_id].append(named(user_id))
    items_of: dict[UUID, list[SharedItem]] = defaultdict(list)
    for item in items:
        items_of[item.checklist_id].append(SharedItem(text=item.text, done=item.done))
    checklists_of: dict[UUID, list[SharedChecklist]] = defaultdict(list)
    for checklist in checklists:
        checklists_of[checklist.card_id].append(
            SharedChecklist(title=checklist.title, items=items_of[checklist.id])
        )
    comments_of: dict[UUID, list[SharedComment]] = defaultdict(list)
    for comment in comments:
        comments_of[comment.card_id].append(
            SharedComment(
                # An imported comment has no account, so its writer's name is all there is.
                name=comment.writer or named(comment.user_id),
                text=comment.text,
                created_at=comment.created_at,
            )
        )
    links_of: dict[UUID, list[SharedUrl]] = defaultdict(list)
    for link in links:
        links_of[link.card_id].append(SharedUrl(name=link.name, url=link.url))
    files_of = {card_id: count for card_id, count in files}

    return SharedBoard(
        title=board.title,
        colour=board.colour,
        lists=[SharedList(id=row.id, title=row.title) for row in lists],
        labels=[SharedLabel(id=row.id, name=row.name, colour=row.colour) for row in labels],
        cards=[
            SharedCard(
                id=card.id,
                list_id=card.list_id,
                title=card.title,
                description=card.description,
                due_at=card.due_at,
                due_done=card.due_done,
                label_ids=sorted(labels_of[card.id]),
                people=sorted(names_of[card.id]),
                checklists=checklists_of[card.id],
                comments=comments_of[card.id],
                links=links_of[card.id],
                files=files_of.get(card.id, 0),
            )
            for card in cards
        ],
    )

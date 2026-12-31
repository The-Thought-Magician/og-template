"""Cards: what they show, where they are, and who and which labels are on them."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.auth import CurrentUser
from app.automations import hooks
from app.boards.access import find
from app.boards.activity import record, trim
from app.boards.rules import Happened, apply, lock_team
from app.config import AppSettings, Settings
from app.db import Session
from app.files import ATTACHED
from app.inputs import Description, Due, Title
from app.live_changes import Teller
from app.models import (
    Board,
    BoardActivity,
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
    Team,
    TeamMember,
    User,
)
from app.order import check_not_archived, end_of, ids_in_order, place, renumber
from app.teams import NO_PERSON, role_of

router = APIRouter(prefix="/api")

CARDS_PER_BOARD = 5000
ACTIVITY_SHOWN = 50

NO_LIST = "That list does not exist."
NO_LABEL = "That label does not exist."
ARCHIVED_LIST = "That list is archived."
ARCHIVE_FIRST = "Archive the card before you delete it."
FORMER = "Former member"


class CardTitle(BaseModel):
    title: Title


class CardChange(BaseModel):
    title: Title | None = None
    description: Description | None = None
    due_at: Due | None = None
    due_done: bool | None = None
    archived: bool | None = None


class Move(BaseModel):
    list_id: UUID
    before: UUID | None


class Progress(BaseModel):
    done: int
    total: int


class CardSummary(BaseModel):
    id: UUID
    list_id: UUID
    title: str
    due_at: datetime | None
    due_done: bool
    label_ids: list[UUID]
    people_ids: list[UUID]
    checklist: Progress
    comment_count: int
    file_count: int
    has_description: bool


class Item(BaseModel):
    id: UUID
    text: str
    done: bool


class Steps(BaseModel):
    id: UUID
    title: str
    items: list[Item]


class Link(BaseModel):
    id: UUID
    name: str
    url: str


class Said(BaseModel):
    id: UUID
    user_id: UUID | None
    name: str | None
    text: str
    created_at: datetime


class Attached(BaseModel):
    id: UUID
    name: str
    size: int
    type: str


class Event(BaseModel):
    id: int
    kind: str
    user_id: UUID | None
    by: str | None
    person_id: UUID | None
    person: str | None
    name: str | None
    created_at: datetime


class Shown(CardSummary):
    board_id: UUID
    description: str
    archived: bool
    checklists: list[Steps]
    links: list[Link]
    comments: list[Said]
    files: list[Attached]
    activity: list[Event]


async def summaries(
    session: AsyncSession,
    *where: ColumnElement[bool],
    order: tuple[Any, ...] = (Card.id,),
    limit: int | None = None,
) -> list[CardSummary]:
    """One query, whatever the number of cards."""
    mine = Checklist.card_id == Card.id
    items = select(func.count()).select_from(ChecklistItem).join(Checklist).where(mine)
    rows = await session.execute(
        select(
            Card,
            select(func.array_agg(CardLabel.label_id))
            .where(CardLabel.card_id == Card.id)
            .scalar_subquery(),
            select(func.array_agg(CardPerson.user_id))
            .where(CardPerson.card_id == Card.id)
            .scalar_subquery(),
            items.where(ChecklistItem.done).scalar_subquery(),
            items.scalar_subquery(),
            select(func.count()).where(CardComment.card_id == Card.id).scalar_subquery(),
            select(func.count())
            .select_from(CardFile)
            .join(File, File.id == CardFile.file_id)
            .where(CardFile.card_id == Card.id, ATTACHED)
            .scalar_subquery(),
        )
        .join(BoardList, BoardList.id == Card.list_id)
        .join(Board, Board.id == Card.board_id)
        .where(*where)
        .order_by(*order)
        .limit(limit)
    )
    return [
        CardSummary(
            id=card.id,
            list_id=card.list_id,
            title=card.title,
            due_at=card.due_at,
            due_done=card.due_done,
            label_ids=sorted(labels or []),
            people_ids=sorted(people or []),
            checklist=Progress(done=done, total=total),
            comment_count=comments,
            file_count=files,
            has_description=bool(card.description),
        )
        for card, labels, people, done, total, comments, files in rows
    ]


async def names(session: AsyncSession, team_id: UUID, ids: set[UUID]) -> dict[UUID, str | None]:
    """The name to show for each. None is a member without one: the page has their email."""
    rows = await session.execute(
        select(User.id, User.name, TeamMember.user_id)
        .outerjoin(TeamMember, (TeamMember.user_id == User.id) & (TeamMember.team_id == team_id))
        .where(User.id.in_(ids))
    )
    return {id: name or (None if member else FORMER) for id, name, member in rows}


async def check_card_room(session: AsyncSession, board_id: UUID) -> None:
    held = await session.scalar(select(func.count()).where(Card.board_id == board_id))
    if (held or 0) >= CARDS_PER_BOARD:
        raise HTTPException(409, f"A board holds {CARDS_PER_BOARD} cards. Delete some first.")


async def write_card(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    list_id: UUID,
    title: str,
    chain: hooks.Chain = hooks.ROOT,
) -> tuple[Board, Card]:
    """Makes a card for this person, or for an automation's maker. The caller commits and tells."""
    await lock_team(session, select(BoardList.board_id).where(BoardList.id == list_id))
    row, board, _ = await find(session, BoardList, list_id, user_id, "member", lock=True)
    if row.archived_at is not None:
        raise HTTPException(409, ARCHIVED_LIST)
    await check_card_room(session, board.id)
    card = Card(
        board_id=board.id,
        list_id=list_id,
        title=title,
        position=await end_of(session, Card, Card.list_id == list_id),
    )
    session.add(card)
    await session.flush()
    await record(session, card, user_id, "card_created", name=row.title)
    await apply(session, board, card, Happened(user_id, "created", card.list_id))
    await hooks.card_event(
        session, settings, board.team_id, board.id, card.id, "card_made", list_id, chain
    )
    return board, card


@router.post("/lists/{list_id}/cards", status_code=201)
async def create_card(
    list_id: UUID,
    body: CardTitle,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> CardSummary:
    board, card = await write_card(session, settings, user.id, list_id, body.title)
    [made] = await summaries(session, Card.id == card.id)
    await session.commit()
    tell(board.team_id, board.id)
    return made


@router.get("/cards/{card_id}")
async def show_card(card_id: UUID, user: CurrentUser, session: Session) -> Shown:
    card, board, _ = await find(session, Card, card_id, user.id, "viewer")
    [summary] = await summaries(session, Card.id == card_id)
    checklists = list(
        await session.scalars(
            select(Checklist)
            .where(Checklist.card_id == card_id)
            .order_by(Checklist.position, Checklist.id)
        )
    )
    items = list(
        await session.scalars(
            select(ChecklistItem)
            .join(Checklist)
            .where(Checklist.card_id == card_id)
            .order_by(ChecklistItem.position, ChecklistItem.id)
        )
    )
    comments = list(
        await session.scalars(
            select(CardComment)
            .where(CardComment.card_id == card_id)
            .order_by(CardComment.created_at, CardComment.id)
        )
    )
    links = await session.scalars(
        select(CardLink)
        .where(CardLink.card_id == card_id)
        .order_by(CardLink.created_at, CardLink.id)
    )
    files = await session.scalars(
        select(File)
        .join(CardFile, CardFile.file_id == File.id)
        .where(CardFile.card_id == card_id, ATTACHED)
        .order_by(CardFile.created_at, File.id)
    )
    events = list(
        await session.scalars(
            select(BoardActivity)
            .where(BoardActivity.card_id == card_id)
            .order_by(BoardActivity.id.desc())
            .limit(ACTIVITY_SHOWN)
        )
    )
    people = {row.user_id for row in (*comments, *events)} | {row.person_id for row in events}
    known = await names(session, board.team_id, {id for id in people if id})

    def shown_name(id: UUID | None) -> str | None:
        return FORMER if id is None else known.get(id, FORMER)

    return Shown(
        **summary.model_dump(),
        board_id=board.id,
        description=card.description,
        archived=card.archived_at is not None,
        checklists=[
            Steps(
                id=checklist.id,
                title=checklist.title,
                items=[
                    Item(id=item.id, text=item.text, done=item.done)
                    for item in items
                    if item.checklist_id == checklist.id
                ],
            )
            for checklist in checklists
        ],
        links=[Link(id=row.id, name=row.name, url=row.url) for row in links],
        comments=[
            Said(
                id=row.id,
                user_id=row.user_id,
                # An imported comment has no account, so its writer's name is all there is.
                name=row.writer or shown_name(row.user_id),
                text=row.text,
                created_at=row.created_at,
            )
            for row in comments
        ],
        files=[
            Attached(id=row.id, name=row.name, size=row.size, type=row.content_type)
            for row in files
        ],
        activity=[
            Event(
                id=row.id,
                kind=row.kind,
                user_id=row.user_id,
                by=shown_name(row.user_id),
                person_id=row.person_id,
                person=None if row.person_id is None else shown_name(row.person_id),
                name=row.name,
                created_at=row.created_at,
            )
            for row in events
        ],
    )


@router.post("/cards/{card_id}", status_code=204)
async def change_card(
    card_id: UUID, body: CardChange, user: CurrentUser, session: Session, tell: Teller
) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    happened: list[str] = []
    if body.title is not None and body.title != card.title:
        card.title = body.title
        happened.append("card_renamed")
    if body.description is not None and body.description != card.description:
        card.description = body.description
        happened.append("description_changed")
    # A null clears the date; a missing field leaves it.
    if "due_at" in body.model_fields_set and body.due_at != card.due_at:
        card.due_at = body.due_at
        happened.append("due_changed")
    if body.due_done is not None and body.due_done != card.due_done:
        card.due_done = body.due_done
        happened.append("due_done" if body.due_done else "due_not_done")
    if body.archived is not None and body.archived != (card.archived_at is not None):
        card.archived_at = datetime.now(UTC) if body.archived else None
        happened.append("card_archived" if body.archived else "card_restored")
    if happened:
        card.updated_at = datetime.now(UTC)
    for kind in happened:
        await record(session, card, user.id, kind)
    await session.commit()
    tell(board.team_id, board.id)


async def write_move(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    card_id: UUID,
    body: Move,
    chain: hooks.Chain = hooks.ROOT,
) -> tuple[UUID, set[UUID]]:
    """Moves a card for this person, or for an automation's maker. Returns the team and the
    boards to tell. The caller commits."""
    await lock_team(session, select(Card.board_id).where(Card.id == card_id))
    # The other board must be locked together with this one. Only a board of the same team.
    here = aliased(Board)
    target = await session.scalar(
        select(Board.id)
        .join(BoardList, BoardList.board_id == Board.id)
        .join(here, here.team_id == Board.team_id)
        .join(Card, Card.board_id == here.id)
        .where(BoardList.id == body.list_id, Card.id == card_id)
    )
    card, board, _ = await find(session, Card, card_id, user_id, "member", lock=True, also=target)
    to = await session.scalar(
        select(BoardList).where(
            BoardList.id == body.list_id,
            BoardList.board_id == target,
            BoardList.archived_at.is_(None),
        )
    )
    if to is None:
        raise HTTPException(422, NO_LIST)
    await check_not_archived(session, Card, body.before)
    source = card.list_id
    if to.board_id != board.id:
        await check_card_room(session, to.board_id)
        await session.execute(delete(CardLabel).where(CardLabel.card_id == card_id))
        await session.execute(
            update(BoardActivity)
            .where(BoardActivity.card_id == card_id)
            .values(board_id=to.board_id)
        )
        await trim(session, to.board_id)
    await place(session, Card, Card.list_id == to.id, card_id, body.before)
    card.board_id = to.board_id
    card.list_id = to.id
    card.updated_at = datetime.now(UTC)
    await session.flush()
    if source != to.id:
        await renumber(session, Card, await ids_in_order(session, Card, Card.list_id == source))
        await record(session, card, user_id, "card_moved", name=to.title)
        await apply(session, board, card, Happened(user_id, "moved", to.id))
        await hooks.card_event(
            session, settings, board.team_id, to.board_id, card_id, "card_moved", to.id, chain
        )
    return board.team_id, {board.id, to.board_id}


@router.post("/cards/{card_id}/move", status_code=204)
async def move_card(
    card_id: UUID,
    body: Move,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> None:
    team_id, boards = await write_move(session, settings, user.id, card_id, body)
    await session.commit()
    tell(team_id, *boards)


@router.delete("/cards/{card_id}", status_code=204)
async def delete_card(card_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    if card.archived_at is None:
        raise HTTPException(409, ARCHIVE_FIRST)
    await session.delete(card)
    await session.flush()
    mine = Card.list_id == card.list_id
    await renumber(session, Card, await ids_in_order(session, Card, mine))
    await session.commit()
    tell(board.team_id, board.id)


async def label_of(session: AsyncSession, board_id: UUID, label_id: UUID) -> str:
    name = await session.scalar(
        select(BoardLabel.name).where(BoardLabel.id == label_id, BoardLabel.board_id == board_id)
    )
    if name is None:
        raise HTTPException(422, NO_LABEL)
    return name


@router.post("/cards/{card_id}/labels/{label_id}", status_code=204)
async def add_label(
    card_id: UUID, label_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    await lock_team(session, select(Card.board_id).where(Card.id == card_id))
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    name = await label_of(session, board.id, label_id)
    added = await session.scalar(
        insert(CardLabel)
        .values(card_id=card_id, label_id=label_id)
        .on_conflict_do_nothing()
        .returning(CardLabel.card_id)
    )
    if added:
        await record(session, card, user.id, "label_added", name=name)
        await apply(session, board, card, Happened(user.id, "labelled", card.list_id, label_id))
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/cards/{card_id}/labels/{label_id}", status_code=204)
async def remove_label(
    card_id: UUID, label_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    name = await label_of(session, board.id, label_id)
    removed = await session.scalar(
        delete(CardLabel)
        .where(CardLabel.card_id == card_id, CardLabel.label_id == label_id)
        .returning(CardLabel.card_id)
    )
    if removed:
        await record(session, card, user.id, "label_removed", name=name)
    await session.commit()
    tell(board.team_id, board.id)


@router.post("/cards/{card_id}/people/{user_id}", status_code=204)
async def add_person(
    card_id: UUID, user_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    # Removing someone locks the team, so this holds it too, and before the board.
    team_id = await session.scalar(
        select(Board.team_id)
        .join(Card, Card.board_id == Board.id)
        .join(TeamMember, TeamMember.team_id == Board.team_id)
        .where(Card.id == card_id, TeamMember.user_id == user.id)
    )
    await session.execute(select(Team.id).where(Team.id == team_id).with_for_update(read=True))
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    if await role_of(session, board.team_id, user_id) is None:
        raise HTTPException(422, NO_PERSON)
    added = await session.scalar(
        insert(CardPerson)
        .values(card_id=card_id, user_id=user_id)
        .on_conflict_do_nothing()
        .returning(CardPerson.card_id)
    )
    if added:
        await record(session, card, user.id, "person_added", person_id=user_id)
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/cards/{card_id}/people/{user_id}", status_code=204)
async def remove_person(
    card_id: UUID, user_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    if await role_of(session, board.team_id, user_id) is None:
        raise HTTPException(422, NO_PERSON)
    removed = await session.scalar(
        delete(CardPerson)
        .where(CardPerson.card_id == card_id, CardPerson.user_id == user_id)
        .returning(CardPerson.card_id)
    )
    if removed:
        await record(session, card, user.id, "person_removed", person_id=user_id)
    await session.commit()
    tell(board.team_id, board.id)

"""Boards, their lists and labels, the archive and the search."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AfterValidator, BaseModel
from sqlalchemy import Uuid, func, literal, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.cards import CardSummary, summaries
from app.boards.fields import TITLE_LENGTH, Colour, Title, storable
from app.boards.order import check_not_archived, end_of, place
from app.boards.templates import OURS, copy_board, make_ours
from app.boards.updates import Teller
from app.config import AppSettings, Settings
from app.db import Session
from app.models import Board, BoardLabel, BoardList, Card, Team, TeamMember, User
from app.teams import Person, find_team, is_pro

router = APIRouter(prefix="/api")

FIRST_LISTS = ("To do", "Doing", "Done")
LISTS_PER_BOARD = 100
LABELS_PER_BOARD = 50
ARCHIVE_PAGE = 100
FOUND_AT_MOST = 50
TEMPLATES_PER_TEAM = 50
NO_TEMPLATE = "That template does not exist."


class NewBoard(BaseModel):
    title: Title
    colour: Colour
    # One of our keys, or the id of a template of the same team.
    template: str | None = None


class BoardChange(BaseModel):
    title: Title | None = None
    colour: Colour | None = None
    archived: bool | None = None


class ListTitle(BaseModel):
    title: Title


class Before(BaseModel):
    before: UUID | None


class NewLabel(BaseModel):
    name: Title
    colour: Colour


class LabelChange(BaseModel):
    name: Title | None = None
    colour: Colour | None = None


class ListChange(BaseModel):
    title: Title | None = None
    archived: bool | None = None


class BoardSummary(BaseModel):
    id: UUID
    title: str
    colour: str
    archived: bool


class Column(BaseModel):
    id: UUID
    title: str


class Label(BaseModel):
    id: UUID
    name: str
    colour: str


class Shown(BoardSummary):
    team_id: UUID
    role: str
    template: bool
    # Whether a share link is on. The link itself is never shown here.
    shared: bool
    lists: list[Column]
    labels: list[Label]
    people: list[Person]
    cards: list[CardSummary]


class Archived(BaseModel):
    kind: str
    id: UUID
    title: str
    list_id: UUID | None
    archived_at: datetime


class Found(CardSummary):
    board_id: UUID
    board_title: str


class OurTemplate(BaseModel):
    key: str
    title: str
    about: str


class TeamTemplate(BaseModel):
    id: UUID
    title: str
    colour: str
    archived: bool


class Templates(BaseModel):
    ours: list[OurTemplate]
    team: list[TeamTemplate]


def summary(board: Board) -> BoardSummary:
    return BoardSummary(
        id=board.id,
        title=board.title,
        colour=board.colour,
        archived=board.archived_at is not None,
    )


async def check_board_room(session: AsyncSession, team_id: UUID, settings: Settings) -> None:
    """Call with the team locked."""
    if await is_pro(session, team_id):
        return
    limit = settings.free_team_boards
    held = await session.scalar(
        select(func.count()).where(
            Board.team_id == team_id, Board.archived_at.is_(None), Board.is_template.is_(False)
        )
    )
    if (held or 0) >= limit:
        raise HTTPException(
            409, f"A free team holds {limit} boards. Upgrade to Pro, or archive a board."
        )


@router.get("/teams/{team_id}/boards")
async def list_boards(team_id: UUID, user: CurrentUser, session: Session) -> list[BoardSummary]:
    await find_team(session, team_id, user.id, "viewer")
    boards = await session.scalars(
        select(Board)
        .where(Board.team_id == team_id, Board.is_template.is_(False))
        .order_by(Board.created_at, Board.id)
    )
    return [summary(board) for board in boards]


async def template_of(session: AsyncSession, team_id: UUID, text: str) -> UUID:
    """The id of a template of the team, locked for the copy. Call with the team locked."""
    try:
        wanted = UUID(text)
    except ValueError:
        raise HTTPException(422, NO_TEMPLATE) from None
    found = await session.scalar(
        select(Board.id)
        .where(Board.id == wanted, Board.team_id == team_id, Board.is_template.is_(True))
        .with_for_update(read=True)
    )
    if found is None:
        raise HTTPException(422, NO_TEMPLATE)
    return found


async def build_board(session: AsyncSession, team_id: UUID, body: NewBoard) -> Board:
    """A new board: with the first three lists, or a copy of one of ours or of a team template."""
    if body.template is None:
        board = Board(team_id=team_id, title=body.title, colour=body.colour)
        session.add(board)
        await session.flush()
        session.add_all(
            BoardList(board_id=board.id, title=title, position=position)
            for position, title in enumerate(FIRST_LISTS, 1)
        )
        return board
    sample = next((row for row in OURS if row["key"] == body.template), None)
    if sample is not None:
        return await make_ours(session, team_id, body.title, body.colour, sample)
    source = await template_of(session, team_id, body.template)
    board = Board(team_id=team_id, title=body.title, colour=body.colour)
    session.add(board)
    await session.flush()
    await copy_board(session, source, board.id)
    return board


@router.post("/teams/{team_id}/boards", status_code=201)
async def create_board(
    team_id: UUID,
    body: NewBoard,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> BoardSummary:
    await find_team(session, team_id, user.id, "member", lock=True)
    await check_board_room(session, team_id, settings)
    board = await build_board(session, team_id, body)
    await session.commit()
    tell(team_id, board.id)
    return summary(board)


@router.get("/teams/{team_id}/templates")
async def list_templates(team_id: UUID, user: CurrentUser, session: Session) -> Templates:
    await find_team(session, team_id, user.id, "viewer")
    rows = await session.execute(
        select(Board.id, Board.title, Board.colour, Board.archived_at)
        .where(Board.team_id == team_id, Board.is_template.is_(True))
        .order_by(Board.created_at, Board.id)
    )
    return Templates(
        ours=[OurTemplate(key=row["key"], title=row["title"], about=row["about"]) for row in OURS],
        team=[
            TeamTemplate(id=id, title=title, colour=colour, archived=archived is not None)
            for id, title, colour, archived in rows
        ],
    )


@router.post("/boards/{board_id}/template", status_code=201)
async def save_template(board_id: UUID, user: CurrentUser, session: Session) -> BoardSummary:
    _, board, _ = await find(session, Board, board_id, user.id, "member")
    # The team is locked first, as for every change, so the count below holds.
    await session.execute(select(Team.id).where(Team.id == board.team_id).with_for_update())
    _, board, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    held = await session.scalar(
        select(func.count()).where(Board.team_id == board.team_id, Board.is_template.is_(True))
    )
    if (held or 0) >= TEMPLATES_PER_TEAM:
        raise HTTPException(409, f"A team holds {TEMPLATES_PER_TEAM} templates. Delete some first.")
    template = Board(
        team_id=board.team_id, title=board.title, colour=board.colour, is_template=True
    )
    session.add(template)
    await session.flush()
    await copy_board(session, board.id, template.id)
    await session.commit()
    return summary(template)


@router.get("/boards/{board_id}")
async def show_board(board_id: UUID, user: CurrentUser, session: Session) -> Shown:
    _, board, role = await find(session, Board, board_id, user.id, "viewer")
    lists = await session.scalars(
        select(BoardList)
        .where(BoardList.board_id == board_id, BoardList.archived_at.is_(None))
        .order_by(BoardList.position, BoardList.id)
    )
    labels = await session.scalars(
        select(BoardLabel)
        .where(BoardLabel.board_id == board_id)
        .order_by(BoardLabel.created_at, BoardLabel.id)
    )
    people = await session.execute(
        select(User.id, User.name, User.email, TeamMember.role)
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == board.team_id)
        .order_by(TeamMember.created_at, User.email)
    )
    cards = await summaries(
        session,
        Card.board_id == board_id,
        Card.archived_at.is_(None),
        BoardList.archived_at.is_(None),
        order=(BoardList.position, Card.position, Card.id),
    )
    return Shown(
        **summary(board).model_dump(),
        team_id=board.team_id,
        role=role,
        template=board.is_template,
        shared=board.share_hash is not None,
        lists=[Column(id=row.id, title=row.title) for row in lists],
        labels=[Label(id=row.id, name=row.name, colour=row.colour) for row in labels],
        people=[
            Person(user_id=id, name=name, email=email, role=theirs)
            for id, name, email, theirs in people
        ],
        cards=cards,
    )


@router.post("/boards/{board_id}", status_code=204)
async def change_board(
    board_id: UUID,
    body: BoardChange,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> None:
    restoring = body.archived is False
    if restoring:
        # The free limit is guarded by the team lock, which comes before the board's.
        _, board, _ = await find(session, Board, board_id, user.id, "member")
        await session.execute(select(Team.id).where(Team.id == board.team_id).with_for_update())
    _, board, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    # A template does not count against the free limit, so it can always come back.
    if restoring and board.archived_at is not None and not board.is_template:
        await check_board_room(session, board.team_id, settings)
        board.archived_at = None
    elif body.archived:
        board.archived_at = board.archived_at or datetime.now(UTC)
    board.title = body.title or board.title
    board.colour = body.colour or board.colour
    await session.commit()
    tell(board.team_id, board_id)


@router.delete("/boards/{board_id}", status_code=204)
async def delete_board(board_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    _, board, _ = await find(session, Board, board_id, user.id, "owner", lock=True)
    await session.delete(board)
    await session.commit()
    tell(board.team_id, board_id)


@router.get("/boards/{board_id}/archive")
async def show_archive(
    board_id: UUID,
    user: CurrentUser,
    session: Session,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[Archived]:
    await find(session, Board, board_id, user.id, "viewer")
    lists = select(
        literal("list").label("kind"),
        BoardList.id,
        BoardList.title,
        null().cast(Uuid).label("list_id"),
        BoardList.archived_at,
    ).where(BoardList.board_id == board_id, BoardList.archived_at.is_not(None))
    cards = select(literal("card"), Card.id, Card.title, Card.list_id, Card.archived_at).where(
        Card.board_id == board_id, Card.archived_at.is_not(None)
    )
    both = union_all(lists, cards).subquery()
    rows = await session.execute(
        select(both)
        .order_by(both.c.archived_at.desc(), both.c.id)
        .offset(offset)
        .limit(ARCHIVE_PAGE)
    )
    return [Archived.model_validate(row, from_attributes=True) for row in rows]


@router.get("/teams/{team_id}/search")
async def search(
    team_id: UUID,
    user: CurrentUser,
    session: Session,
    q: Annotated[str, Query(max_length=TITLE_LENGTH), AfterValidator(storable)],
) -> list[Found]:
    await find_team(session, team_id, user.id, "viewer")
    wanted = q.strip()
    if not wanted:
        return []
    # What a person types stands for itself, % and _ too.
    for special in ("\\", "%", "_"):
        wanted = wanted.replace(special, f"\\{special}")
    pattern = f"%{wanted}%"
    cards = await summaries(
        session,
        Board.team_id == team_id,
        Board.archived_at.is_(None),
        Board.is_template.is_(False),
        BoardList.archived_at.is_(None),
        Card.archived_at.is_(None),
        or_(Card.title.ilike(pattern, escape="\\"), Card.description.ilike(pattern, escape="\\")),
        order=(Card.updated_at.desc(), Card.id),
        limit=FOUND_AT_MOST,
    )
    rows = await session.execute(
        select(Card.id, Board.id, Board.title)
        .join(Board, Board.id == Card.board_id)
        .where(Card.id.in_([card.id for card in cards]))
    )
    boards = {card: (board, title) for card, board, title in rows}
    return [
        Found(**card.model_dump(), board_id=boards[card.id][0], board_title=boards[card.id][1])
        for card in cards
        # A card can be deleted between the two reads.
        if card.id in boards
    ]


@router.post("/boards/{board_id}/lists", status_code=201)
async def create_list(
    board_id: UUID, body: ListTitle, user: CurrentUser, session: Session, tell: Teller
) -> Column:
    _, board, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    mine = BoardList.board_id == board_id
    # Archived lists count: nothing deletes one, but it can be brought back and renamed.
    if (await session.scalar(select(func.count()).where(mine)) or 0) >= LISTS_PER_BOARD:
        raise HTTPException(409, f"A board holds {LISTS_PER_BOARD} lists, archived ones too.")
    row = BoardList(
        board_id=board_id, title=body.title, position=await end_of(session, BoardList, mine)
    )
    session.add(row)
    await session.commit()
    tell(board.team_id, board_id)
    return Column(id=row.id, title=row.title)


@router.post("/lists/{list_id}", status_code=204)
async def change_list(
    list_id: UUID, body: ListChange, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, _ = await find(session, BoardList, list_id, user.id, "member", lock=True)
    row.title = body.title or row.title
    if body.archived is not None:
        row.archived_at = (row.archived_at or datetime.now(UTC)) if body.archived else None
    await session.commit()
    tell(board.team_id, board.id)


@router.post("/lists/{list_id}/move", status_code=204)
async def move_list(
    list_id: UUID, body: Before, user: CurrentUser, session: Session, tell: Teller
) -> None:
    _, board, _ = await find(session, BoardList, list_id, user.id, "member", lock=True)
    await check_not_archived(session, BoardList, body.before)
    await place(session, BoardList, BoardList.board_id == board.id, list_id, body.before)
    await session.commit()
    tell(board.team_id, board.id)


@router.post("/boards/{board_id}/labels", status_code=201)
async def create_label(
    board_id: UUID, body: NewLabel, user: CurrentUser, session: Session, tell: Teller
) -> Label:
    _, board, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    held = await session.scalar(select(func.count()).where(BoardLabel.board_id == board_id))
    if (held or 0) >= LABELS_PER_BOARD:
        raise HTTPException(409, f"A board holds {LABELS_PER_BOARD} labels.")
    row = BoardLabel(board_id=board_id, name=body.name, colour=body.colour)
    session.add(row)
    await session.commit()
    tell(board.team_id, board_id)
    return Label(id=row.id, name=row.name, colour=row.colour)


@router.post("/labels/{label_id}", status_code=204)
async def change_label(
    label_id: UUID, body: LabelChange, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, _ = await find(session, BoardLabel, label_id, user.id, "member", lock=True)
    row.name = body.name or row.name
    row.colour = body.colour or row.colour
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/labels/{label_id}", status_code=204)
async def delete_label(label_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    row, board, _ = await find(session, BoardLabel, label_id, user.id, "member", lock=True)
    await session.delete(row)
    await session.commit()
    tell(board.team_id, board.id)

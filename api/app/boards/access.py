"""Finds a board, or something on one, and checks the person's role. Every route goes through here.

A change locks the board first and only then reads the role and the rows it works on, so two
parallel requests see each other's work. Locks are taken in the order team, board, account.
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Board,
    BoardLabel,
    BoardList,
    Card,
    CardComment,
    CardLink,
    Checklist,
    ChecklistItem,
    TeamMember,
)
from app.teams import NOT_ALLOWED, RANK, Role

CHANGED = "This changed while you worked. Try again."

# The joins that lead from each thing to its board, and what a person calls it.
PATHS: dict[type, tuple[str, tuple[tuple[type, Any], ...]]] = {
    Board: ("board", ()),
    BoardList: ("list", ((Board, Board.id == BoardList.board_id),)),
    BoardLabel: ("label", ((Board, Board.id == BoardLabel.board_id),)),
    Card: ("card", ((Board, Board.id == Card.board_id),)),
    CardComment: (
        "comment",
        ((Card, Card.id == CardComment.card_id), (Board, Board.id == Card.board_id)),
    ),
    CardLink: (
        "link",
        ((Card, Card.id == CardLink.card_id), (Board, Board.id == Card.board_id)),
    ),
    Checklist: (
        "checklist",
        ((Card, Card.id == Checklist.card_id), (Board, Board.id == Card.board_id)),
    ),
    ChecklistItem: (
        "item",
        (
            (Checklist, Checklist.id == ChecklistItem.checklist_id),
            (Card, Card.id == Checklist.card_id),
            (Board, Board.id == Card.board_id),
        ),
    ),
}


async def find[
    Row: (Board, BoardList, BoardLabel, Card, CardComment, CardLink, Checklist, ChecklistItem)
](
    session: AsyncSession,
    model: type[Row],
    id: UUID,
    user_id: UUID,
    needed: Role,
    *,
    lock: bool = False,
    also: UUID | None = None,
) -> tuple[Row, Board, str]:
    """The thing, its board and the person's role in the board's team.

    With `lock`, the board, and `also` for a move to another board, stay locked until the
    transaction ends. Everything is read again after that.
    """
    name, joins = PATHS[model]
    missing = HTTPException(404, f"That {name} does not exist.")

    def theirs[*Columns](query: Select[*Columns]) -> Select[*Columns]:
        for table, on in joins:
            query = query.join(table, on)
        return query.join(TeamMember, TeamMember.team_id == Board.team_id).where(
            model.id == id, TeamMember.user_id == user_id
        )

    locked: UUID | None = None
    if lock:
        # Membership is checked first, so an outsider cannot hold another team's board.
        locked = await session.scalar(theirs(select(Board.id).select_from(model)))
        if locked is None:
            raise missing
        wanted = [locked] if also is None else [locked, also]
        await session.execute(
            select(Board.id).where(Board.id.in_(wanted)).order_by(Board.id).with_for_update()
        )
    found = (
        await session.execute(
            theirs(select(model, Board, TeamMember.role)).execution_options(populate_existing=True)
        )
    ).one_or_none()
    if found is None:
        raise missing
    row, board, role = found
    # A card moved to another board while this request waited: that board is not locked.
    if locked is not None and board.id != locked:
        raise HTTPException(409, CHANGED)
    if RANK[role] < RANK[needed]:
        raise HTTPException(403, NOT_ALLOWED)
    return row, board, role

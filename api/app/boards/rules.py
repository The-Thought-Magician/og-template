"""Rules: when something happens to a card, do one thing to it. Members make and delete them."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.activity import record
from app.boards.order import end_of, ids_in_order, renumber
from app.boards.updates import Teller
from app.db import Session
from app.models import (
    Board,
    BoardLabel,
    BoardList,
    BoardRule,
    Card,
    CardLabel,
    CardPerson,
    Checklist,
    ChecklistItem,
    Team,
)
from app.teams import NO_PERSON, role_of

router = APIRouter(prefix="/api")

RULES_PER_BOARD = 50
NOT_ON_BOARD = "Every list and label must be on this board."
FULL = f"A board holds {RULES_PER_BOARD} rules. Delete some first."
NO_RULE = "That rule does not exist."


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OnCreate(Strict):
    kind: Literal["created"]
    list_id: UUID


class OnMove(Strict):
    kind: Literal["moved"]
    list_id: UUID


class OnLabel(Strict):
    kind: Literal["labelled"]
    label_id: UUID


class OnChecklists(Strict):
    """Any list when none is named."""

    kind: Literal["checklists_done"]
    list_id: UUID | None = None


Trigger = Annotated[OnCreate | OnMove | OnLabel | OnChecklists, Field(discriminator="kind")]


class MoveTo(Strict):
    kind: Literal["move"]
    to_list_id: UUID


class LabelWith(Strict):
    kind: Literal["label"]
    with_label_id: UUID


class UnlabelWith(Strict):
    kind: Literal["unlabel"]
    with_label_id: UUID


class AssignTo(Strict):
    kind: Literal["assign"]
    user_id: UUID


class TickAll(Strict):
    kind: Literal["tick"]


class MarkDone(Strict):
    kind: Literal["done"]


class DueIn(Strict):
    kind: Literal["due_in"]
    days: int = Field(ge=0, le=365)


class ArchiveCard(Strict):
    kind: Literal["archive"]


Action = Annotated[
    MoveTo | LabelWith | UnlabelWith | AssignTo | TickAll | MarkDone | DueIn | ArchiveCard,
    Field(discriminator="kind"),
]

# The columns each kind of trigger and action keeps, as the body names them.
TRIGGER_FIELDS: dict[str, tuple[str, ...]] = {
    "created": ("list_id",),
    "moved": ("list_id",),
    "labelled": ("label_id",),
    "checklists_done": ("list_id",),
}
ACTION_FIELDS: dict[str, tuple[str, ...]] = {
    "move": ("to_list_id",),
    "label": ("with_label_id",),
    "unlabel": ("with_label_id",),
    "assign": ("user_id",),
    "tick": (),
    "done": (),
    "due_in": ("days",),
    "archive": (),
}


class RuleIn(Strict):
    trigger: Trigger
    action: Action


class RuleShown(BaseModel):
    id: UUID
    trigger: Trigger
    action: Action


def shown(row: BoardRule) -> RuleShown:
    trigger = {"kind": row.trigger, **{f: getattr(row, f) for f in TRIGGER_FIELDS[row.trigger]}}
    action = {"kind": row.action, **{f: getattr(row, f) for f in ACTION_FIELDS[row.action]}}
    return RuleShown.model_validate({"id": row.id, "trigger": trigger, "action": action})


def new_row(board_id: UUID, body: RuleIn) -> BoardRule:
    return BoardRule(
        board_id=board_id,
        trigger=body.trigger.kind,
        action=body.action.kind,
        **body.trigger.model_dump(exclude={"kind"}),
        **body.action.model_dump(exclude={"kind"}),
    )


async def lock_team(session: AsyncSession, board_of: Select[UUID]) -> None:
    """Locks the team of a board before the board itself. Removing a person takes the team
    first as well, so the two cannot wait for each other."""
    await session.execute(
        select(Team.id)
        .join(Board, Board.team_id == Team.id)
        .where(Board.id == board_of.scalar_subquery())
        .with_for_update(read=True, of=Team)
    )


async def all_on(
    session: AsyncSession, model: type[BoardList] | type[BoardLabel], board_id: UUID, ids: set[UUID]
) -> bool:
    found = await session.scalars(
        select(model.id).where(model.board_id == board_id, model.id.in_(ids))
    )
    return set(found) == ids


async def check_refs(session: AsyncSession, team_id: UUID, board_id: UUID, row: BoardRule) -> None:
    lists = {id for id in (row.list_id, row.to_list_id) if id is not None}
    labels = {id for id in (row.label_id, row.with_label_id) if id is not None}
    if not (
        await all_on(session, BoardList, board_id, lists)
        and await all_on(session, BoardLabel, board_id, labels)
    ):
        raise HTTPException(422, NOT_ON_BOARD)
    if row.user_id is not None and await role_of(session, team_id, row.user_id) is None:
        raise HTTPException(422, NO_PERSON)


@router.get("/boards/{board_id}/rules")
async def list_rules(board_id: UUID, user: CurrentUser, session: Session) -> list[RuleShown]:
    await find(session, Board, board_id, user.id, "viewer")
    rows = await session.scalars(
        select(BoardRule)
        .where(BoardRule.board_id == board_id)
        .order_by(BoardRule.created_at, BoardRule.id)
    )
    return [shown(row) for row in rows]


@router.post("/boards/{board_id}/rules", status_code=201)
async def create_rule(
    board_id: UUID, body: RuleIn, user: CurrentUser, session: Session, tell: Teller
) -> RuleShown:
    await lock_team(session, select(Board.id).where(Board.id == board_id))
    board, _, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    row = new_row(board.id, body)
    await check_refs(session, board.team_id, board.id, row)
    held = await session.scalar(select(func.count()).where(BoardRule.board_id == board.id))
    if (held or 0) >= RULES_PER_BOARD:
        raise HTTPException(409, FULL)
    session.add(row)
    await session.flush()
    made = shown(row)
    await session.commit()
    tell(board.team_id, board.id)
    return made


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    board_id = await session.scalar(select(BoardRule.board_id).where(BoardRule.id == rule_id))
    if board_id is None:
        raise HTTPException(404, NO_RULE)
    board, _, _ = await find(session, Board, board_id, user.id, "member", lock=True)
    await session.execute(delete(BoardRule).where(BoardRule.id == rule_id))
    await session.commit()
    tell(board.team_id, board.id)


TriggerKind = Literal["created", "moved", "labelled", "checklists_done"]


@dataclass(frozen=True)
class Happened:
    """What a change did, who made it, and the card's list (and label) at that moment."""

    by: UUID
    kind: TriggerKind
    list_id: UUID
    label_id: UUID | None = None


Step = Callable[[AsyncSession, Board, Card, BoardRule], Awaitable[bool]]


def fires(rule: BoardRule, happened: Happened) -> bool:
    if rule.trigger != happened.kind:
        return False
    if rule.trigger == "labelled":
        return rule.label_id == happened.label_id
    return rule.list_id is None or rule.list_id == happened.list_id


async def move_to_list(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    target = await session.scalar(
        select(BoardList.id).where(
            BoardList.id == rule.to_list_id,
            BoardList.board_id == card.board_id,
            BoardList.archived_at.is_(None),
        )
    )
    if target is None or target == card.list_id:
        return False
    source = card.list_id
    position = await end_of(session, Card, Card.list_id == target)
    card.list_id = target
    card.position = position
    card.updated_at = datetime.now(UTC)
    await session.flush()
    await renumber(session, Card, await ids_in_order(session, Card, Card.list_id == source))
    return True


async def add_label(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    added = await session.scalar(
        insert(CardLabel)
        .values(card_id=card.id, label_id=rule.with_label_id)
        .on_conflict_do_nothing()
        .returning(CardLabel.card_id)
    )
    return added is not None


async def remove_label(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    removed = await session.scalar(
        delete(CardLabel)
        .where(CardLabel.card_id == card.id, CardLabel.label_id == rule.with_label_id)
        .returning(CardLabel.card_id)
    )
    return removed is not None


async def assign_person(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    # The team is locked before the board, so membership cannot change until this ends.
    if rule.user_id is None or await role_of(session, board.team_id, rule.user_id) is None:
        return False
    added = await session.scalar(
        insert(CardPerson)
        .values(card_id=card.id, user_id=rule.user_id)
        .on_conflict_do_nothing()
        .returning(CardPerson.card_id)
    )
    return added is not None


async def tick_all(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    ticked = await session.scalars(
        update(ChecklistItem)
        .where(
            ChecklistItem.done.is_(False),
            ChecklistItem.checklist_id.in_(
                select(Checklist.id).where(Checklist.card_id == card.id)
            ),
        )
        .values(done=True)
        .returning(ChecklistItem.id)
    )
    return len(list(ticked)) > 0


async def mark_done(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    if card.due_at is None or card.due_done:
        return False
    card.due_done = True
    card.updated_at = datetime.now(UTC)
    return True


async def set_due(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    card.due_at = datetime.now(UTC) + timedelta(days=rule.days or 0)
    card.due_done = False
    card.updated_at = datetime.now(UTC)
    return True


async def archive_card(session: AsyncSession, board: Board, card: Card, rule: BoardRule) -> bool:
    card.archived_at = datetime.now(UTC)
    return True


STEPS: dict[str, Step] = {
    "move": move_to_list,
    "label": add_label,
    "unlabel": remove_label,
    "assign": assign_person,
    "tick": tick_all,
    "done": mark_done,
    "due_in": set_due,
    "archive": archive_card,
}


async def apply(session: AsyncSession, board: Board, card: Card, happened: Happened) -> None:
    """Runs the rules that this change sets off, oldest first, in the caller's transaction.

    Call it after the change, with the team and the board locked. A rule that does nothing is
    passed over. A rule never starts another rule, and an archived card is left alone.
    """
    rules = list(
        await session.scalars(
            select(BoardRule)
            .where(BoardRule.board_id == card.board_id)
            .order_by(BoardRule.created_at, BoardRule.id)
        )
    )
    for rule in rules:
        if (
            card.archived_at is None
            and fires(rule, happened)
            and await STEPS[rule.action](session, board, card, rule)
        ):
            await record(
                session, card, happened.by, "rule", name=rule.action, person_id=rule.user_id
            )


async def checklists_finished(
    session: AsyncSession, board: Board, checklist_id: UUID, by: UUID
) -> None:
    """Call after a tick that may have been the last open item of its card."""
    card = (
        await session.execute(
            select(Card)
            .join(Checklist, Checklist.card_id == Card.id)
            .where(Checklist.id == checklist_id)
        )
    ).scalar_one()
    open_left = await session.scalar(
        select(func.count())
        .select_from(ChecklistItem)
        .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
        .where(Checklist.card_id == card.id, ChecklistItem.done.is_(False))
    )
    if open_left == 0:
        await apply(session, board, card, Happened(by, "checklists_done", card.list_id))

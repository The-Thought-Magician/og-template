"""A proposed task becomes a card, once. The person picks the board and the list.

The card is made by the same route as on a board, so its rules and history apply. The meeting is
locked first, so two requests for one task cannot both make a card.
"""

from datetime import UTC, datetime, time
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.auth import CurrentUser
from app.boards.access import find as find_on_board
from app.boards.cards import CardTitle, create_card
from app.config import AppSettings
from app.db import Session
from app.inputs import TITLE_LENGTH
from app.live_changes import Teller
from app.meetings.access import find
from app.meetings.notes import Notes
from app.models import BoardList, Card, CardPerson, MeetingCard

router = APIRouter(prefix="/api")

MADE = "This task already has a card."
NO_TASK = "That task does not exist."
NOT_ON_BOARD = "Pick a list of that board."


class Placed(BaseModel):
    board_id: UUID
    list_id: UUID


class Made(BaseModel):
    card_id: UUID


@router.post("/meetings/{meeting_id}/tasks/{task_id}/card", status_code=201)
async def make_card(
    meeting_id: UUID,
    task_id: UUID,
    body: Placed,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> Made:
    meeting = await find(session, meeting_id, user.id, lock=True)
    if meeting.notes is None:
        raise HTTPException(404, NO_TASK)
    tasks = Notes.model_validate(meeting.notes).tasks
    chosen = [task for task in tasks if task.id == task_id]
    if not chosen:
        raise HTTPException(404, NO_TASK)
    if await session.get(MeetingCard, (meeting.id, task_id)) is not None:
        raise HTTPException(409, MADE)
    _, board, _ = await find_on_board(
        session, BoardList, body.list_id, user.id, "member", lock=True
    )
    if board.id != body.board_id:
        raise HTTPException(422, NOT_ON_BOARD)
    # Saved in the same transaction as the card, which create_card commits.
    link = MeetingCard(meeting_id=meeting.id, task_id=task_id, card_id=None)
    session.add(link)
    title = CardTitle(title=chosen[0].text[:TITLE_LENGTH])
    made = await create_card(body.list_id, title, user, session, settings, tell)
    link.card_id = made.id
    # The person and the date are kept only when the meeting matched them to a member and a day.
    task = chosen[0]
    if task.who is not None and task.who.user is not None:
        session.add(CardPerson(card_id=made.id, user_id=task.who.user))
    if task.when is not None and task.when.day is not None:
        card = await session.get(Card, made.id)
        assert card is not None
        card.due_at = datetime.combine(task.when.day, time.min, tzinfo=UTC)
    await session.commit()
    return Made(card_id=made.id)

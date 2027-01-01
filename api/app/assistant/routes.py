"""The Assistant page. Every route answers 404 to anyone but the owner."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel
from sqlalchemy import select

from app.assistant import budget, voice
from app.assistant.access import Owner
from app.assistant.arguments import Body
from app.assistant.browser.driver import driver_for
from app.assistant.gate import Gate, Refused
from app.assistant.google_api import Google
from app.assistant.loop import UPDATED, Assistant, Unavailable
from app.assistant.notes import Kind
from app.assistant.text import clean
from app.assistant.toolbox import toolbox
from app.assistant.worker import new_link_code
from app.db import Session
from app.models import (
    AssistantAction,
    AssistantEvent,
    AssistantMessage,
    AssistantNote,
    AssistantNotice,
    AssistantReminder,
    AssistantState,
)
from app.platforms.transcribe import EXTENSIONS, MAX_BYTES, Audio, Unusable

router = APIRouter(prefix="/api/assistant")
log = logging.getLogger("app.assistant")
SHOWN = 50

UtcTime = Annotated[datetime, AfterValidator(lambda time: time.astimezone(UTC))]


class Budget(BaseModel):
    # Decimal text in dollars, made from the billionths without floats.
    spent_usd: Decimal
    limit_usd: Decimal
    timezone: str


class Telegram(BaseModel):
    configured: bool
    linked: bool


class Said(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    text: str


class Approval(BaseModel):
    id: UUID
    preview: str
    expires_at: UtcTime


class Activity(BaseModel):
    id: UUID
    tool: str
    status: str
    preview: str
    result: str
    created_at: UtcTime
    can_undo: bool


class Reminder(BaseModel):
    id: UUID
    text: str
    ask_ai: bool
    due_at: UtcTime
    repeat: str


class Event(BaseModel):
    id: UUID
    title: str
    starts_at: UtcTime
    ends_at: UtcTime | None
    details: str


class Note(BaseModel):
    id: UUID
    kind: str
    content: str
    from_others: bool


class Notice(BaseModel):
    id: UUID
    text: str
    created_at: UtcTime
    delivery: Literal["waiting", "sent", "unconfirmed"]


class Overview(BaseModel):
    stopped: bool
    # The longest recording that is taken. None when voice is off.
    voice_seconds: int | None
    telegram: Telegram
    budget: Budget
    messages: list[Said]
    approvals: list[Approval]
    activity: list[Activity]
    reminders: list[Reminder]
    events: list[Event]
    notes: list[Note]
    notices: list[Notice]


def _assistant(request: Request) -> Assistant:
    state = request.app.state
    google = Google(state.http, state.sessions, state.settings)
    browser = driver_for(state.settings)
    gate = Gate(state.sessions, state.settings, toolbox(browser), state.email, state.live, google)
    return Assistant(gate, state.ai)


def _said(row: AssistantMessage) -> Said | None:
    words = [block["text"] for block in row.content if block["type"] == "text"]
    if not words:
        return None
    # The owner's words come after any note from the app.
    text = words[-1] if row.role == "user" else "".join(words)
    return Said.model_validate({"id": row.id, "role": row.role, "text": text})


def _delivery(notice: AssistantNotice) -> str:
    if notice.delivered_at:
        return "sent"
    return "unconfirmed" if notice.attempted_at else "waiting"


@router.get("")
async def overview(user: Owner, request: Request, session: Session) -> Overview:
    assistant = _assistant(request)
    settings = assistant.settings
    now = datetime.now(UTC)
    await assistant.gate.recover(user.id, now)
    # Reading the page never starts a chat: the old one stays in view until the owner speaks.
    chat = await assistant.latest(user.id)
    state = await session.get(AssistantState, user.id)
    messages = await session.scalars(
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == (chat.id if chat else None))
        .order_by(AssistantMessage.position)
    )
    shown = [said for row in messages if (said := _said(row))]
    if chat and chat.after_update:
        first = next((said for said in shown if said.role == "assistant"), None)
        if first:
            first.text = f"{UPDATED}\n\n{first.text}"
    mine = AssistantAction.user_id == user.id
    waiting = await session.scalars(
        select(AssistantAction)
        .where(mine, AssistantAction.status == "waiting")
        .order_by(AssistantAction.position)
    )
    activity = await session.scalars(
        select(AssistantAction).where(mine).order_by(AssistantAction.position.desc()).limit(SHOWN)
    )
    reminders = await session.scalars(
        select(AssistantReminder)
        .where(AssistantReminder.user_id == user.id, AssistantReminder.due_at.is_not(None))
        .order_by(AssistantReminder.due_at)
    )
    events = await session.scalars(
        select(AssistantEvent)
        .where(AssistantEvent.user_id == user.id)
        .order_by(AssistantEvent.starts_at.desc())
        .limit(SHOWN)
    )
    notes = await session.scalars(
        select(AssistantNote)
        .where(AssistantNote.user_id == user.id)
        .order_by(AssistantNote.updated_at.desc())
    )
    notices = await session.scalars(
        select(AssistantNotice)
        .where(AssistantNotice.user_id == user.id, AssistantNotice.action_id.is_(None))
        .order_by(AssistantNotice.position.desc())
        .limit(10)
    )
    spent = await budget.spent(session, settings, user.id, now)
    allowed = await budget.allowance(session, settings, user.id)
    return Overview(
        stopped=state is not None and state.stopped,
        voice_seconds=getattr(request.app.state.transcriber, "max_seconds", None),
        telegram=Telegram(
            configured=settings.telegram_bot_token is not None,
            linked=state is not None and state.telegram_id is not None,
        ),
        budget=Budget(
            spent_usd=Decimal(spent) / budget.BILLIONTHS,
            limit_usd=Decimal(allowed) / budget.BILLIONTHS,
            timezone=settings.assistant_timezone,
        ),
        messages=shown,
        approvals=[Approval.model_validate(row, from_attributes=True) for row in waiting],
        activity=[
            Activity(
                id=row.id,
                tool=row.tool,
                status=row.status,
                preview=row.preview,
                result=row.result,
                created_at=row.created_at,
                can_undo=row.status == "done" and row.undo is not None,
            )
            for row in activity
        ],
        reminders=[Reminder.model_validate(row, from_attributes=True) for row in reminders],
        events=[Event.model_validate(row, from_attributes=True) for row in events],
        notes=[
            Note(id=row.id, kind=row.kind, content=row.content, from_others=row.tainted)
            for row in notes
        ],
        notices=[
            Notice.model_validate(
                {
                    "id": row.id,
                    "text": row.text,
                    "created_at": row.created_at,
                    "delivery": _delivery(row),
                }
            )
            for row in notices
        ],
    )


class Question(BaseModel):
    content: Body


def _event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


@router.post("/messages")
async def say(body: Question, user: Owner, request: Request) -> StreamingResponse:
    assistant = _assistant(request)
    if assistant.client is None:
        raise HTTPException(503, "AI is not set up yet.")
    if await assistant.gate.stopped(user.id):
        raise HTTPException(409, "The assistant is stopped.")
    conversation = await assistant.conversation(user.id)
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def work() -> None:
        last = _event("done", {})
        try:
            async for piece in assistant.turn(user.id, conversation, body.content):
                queue.put_nowait(_event("text", {"text": piece}))
        except budget.Spent as error:
            last = _event("error", {"detail": str(error)})
        except Unavailable as error:
            last = _event("error", {"detail": str(error)})
        except Exception:
            log.exception("Could not answer the owner")
            last = _event("error", {"detail": "Something went wrong. Try again."})
        queue.put_nowait(last)
        queue.put_nowait(None)

    # Its own task, so that closing the page does not stop a tool halfway.
    task = asyncio.create_task(work())
    request.app.state.turns.add(task)
    task.add_done_callback(request.app.state.turns.discard)

    async def events() -> AsyncIterator[str]:
        while (item := await queue.get()) is not None:
            yield item

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


class Heard(BaseModel):
    text: str


@router.post("/voice")
async def hear(user: Owner, request: Request) -> Heard:
    """Only turns the recording into text. The page then sends it as a typed message."""
    transcriber = request.app.state.transcriber
    if transcriber is None:
        raise HTTPException(404, "Not Found")
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind not in EXTENSIONS:
        raise HTTPException(415, "Send a recording.")
    if await _assistant(request).gate.stopped(user.id):
        raise HTTPException(409, "The assistant is stopped.")
    # Kept in memory: an upload form would put a large file on disk.
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(413, voice.TOO_BIG)
    try:
        return Heard(text=await voice.words(transcriber, Audio(bytes(data), kind)))
    except Unusable as error:
        raise HTTPException(422, str(error)) from error


@router.post("/new", status_code=204)
async def new_chat(user: Owner, request: Request) -> None:
    await _assistant(request).new_conversation(user.id)


class Decision(BaseModel):
    status: str


@router.post("/approvals/{action_id}/{answer}")
async def decide(
    action_id: UUID, answer: Literal["approve", "refuse"], user: Owner, request: Request
) -> Decision:
    try:
        status = await _assistant(request).gate.decide(user.id, action_id, answer == "approve")
    except Refused as error:
        raise HTTPException(409, str(error)) from error
    return Decision(status=status)


@router.post("/actions/{action_id}/undo", status_code=204)
async def undo(action_id: UUID, user: Owner, request: Request) -> None:
    try:
        await _assistant(request).gate.undo(user.id, action_id)
    except Refused as error:
        raise HTTPException(409, str(error)) from error


class Stop(BaseModel):
    stopped: bool


@router.post("/stop", status_code=204)
async def stop(body: Stop, user: Owner, request: Request) -> None:
    await _assistant(request).gate.stop(user.id, body.stopped)


class NewNote(BaseModel):
    kind: Kind
    content: Body


class NoteText(BaseModel):
    content: Body


@router.post("/notes", status_code=201)
async def create_note(body: NewNote, user: Owner, session: Session) -> None:
    session.add(AssistantNote(user_id=user.id, kind=body.kind, content=clean(body.content)))
    await session.commit()


async def _owned[T: AssistantNote | AssistantEvent | AssistantReminder](
    session: Session, model: type[T], row_id: UUID, owner: UUID
) -> T:
    row = await session.get(model, row_id)
    if row is None or row.user_id != owner:
        raise HTTPException(404, "Not Found")
    return row


@router.post("/notes/{note_id}", status_code=204)
async def change_note(note_id: UUID, body: NoteText, user: Owner, session: Session) -> None:
    note = await _owned(session, AssistantNote, note_id, user.id)
    note.content = clean(body.content)
    note.updated_at = datetime.now(UTC)
    # The owner has read and saved it, so it is now their words.
    note.tainted = False
    await session.commit()


@router.post("/notes/{row_id}/delete", status_code=204)
async def delete_note(row_id: UUID, user: Owner, session: Session) -> None:
    await session.delete(await _owned(session, AssistantNote, row_id, user.id))
    await session.commit()


@router.post("/events/{row_id}/delete", status_code=204)
async def delete_event(row_id: UUID, user: Owner, session: Session) -> None:
    await session.delete(await _owned(session, AssistantEvent, row_id, user.id))
    await session.commit()


@router.post("/reminders/{row_id}/delete", status_code=204)
async def delete_reminder(row_id: UUID, user: Owner, session: Session) -> None:
    await session.delete(await _owned(session, AssistantReminder, row_id, user.id))
    await session.commit()


class Code(BaseModel):
    code: str


@router.post("/telegram/code")
async def link_code(user: Owner, request: Request) -> Code:
    return Code(code=await new_link_code(_assistant(request).gate, user.id, datetime.now(UTC)))


@router.post("/telegram/unlink", status_code=204)
async def unlink(user: Owner, request: Request, session: Session) -> None:
    state = await _assistant(request).gate.state(session, user.id)
    state.telegram_id = state.link_hash = state.link_expires_at = None
    await session.commit()

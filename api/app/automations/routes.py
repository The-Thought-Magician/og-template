"""Automations of a book or board: make, switch on or off, delete, and read their runs.

Every route goes through `find` for the book or board, as the rest of the app does. A stop
link from an email, and the notes in the app, need no sign-in or belong to the person only.
"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, digest
from app.automations.describe import describe
from app.automations.saved import Made, Shown, change, make, shown
from app.automations.shapes import OWNER_STEPS, NewAutomation
from app.boards.access import find
from app.config import AppSettings
from app.db import Session
from app.models import (
    Automation,
    AutomationRun,
    AutomationStop,
    Board,
    Book,
    Notice,
)
from app.teams import Role

router = APIRouter(prefix="/api")

NO_AUTOMATION = "That automation does not exist."
NO_LINK = "That link does not work."
NO_NOTICE = "That note does not exist."
OWNER_TO_TURN_ON = "Only an owner can turn on an automation with email or web address steps."
RUNS_SHOWN = 50


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Switch(Strict):
    turned_on: bool
    test: bool


class RunShown(BaseModel):
    id: UUID
    state: str
    depth: int
    target_id: UUID | None
    what: str
    created_at: datetime


class StopIn(Strict):
    token: str = Field(min_length=20, max_length=200)


class NoticeShown(BaseModel):
    id: UUID
    team_id: UUID | None
    text: str
    read_at: datetime | None
    created_at: datetime


async def reach(
    session: AsyncSession, automation_id: UUID, user_id: UUID, needed: Role, *, lock: bool = False
) -> tuple[Automation, Role]:
    """The automation and the person's role on its book or board. An unknown id and a person
    outside the team both get a 404, from `find`."""
    found = (
        await session.execute(
            select(Automation.book_id, Automation.board_id).where(Automation.id == automation_id)
        )
    ).one_or_none()
    if found is None:
        raise HTTPException(404, NO_AUTOMATION)
    book_id, board_id = found.tuple()
    if book_id is not None:
        _, _, role = await find(session, Book, book_id, user_id, needed, lock=lock)
    else:
        assert board_id is not None
        _, _, role = await find(session, Board, board_id, user_id, needed, lock=lock)
    automation = await session.get(Automation, automation_id, populate_existing=True)
    assert automation is not None
    return automation, role


async def listed(session: AsyncSession, where: ColumnElement[bool]) -> list[Shown]:
    rows = await session.scalars(
        select(Automation).where(where).order_by(Automation.created_at, Automation.id)
    )
    return [shown(row) for row in rows]


@router.get("/books/{book_id}/automations")
async def list_book_automations(book_id: UUID, user: CurrentUser, session: Session) -> list[Shown]:
    await find(session, Book, book_id, user.id, "viewer")
    return await listed(session, Automation.book_id == book_id)


@router.get("/boards/{board_id}/automations")
async def list_board_automations(
    board_id: UUID, user: CurrentUser, session: Session
) -> list[Shown]:
    await find(session, Board, board_id, user.id, "viewer")
    return await listed(session, Automation.board_id == board_id)


@router.post("/books/{book_id}/automations", status_code=201)
async def make_book_automation(
    book_id: UUID, body: NewAutomation, user: CurrentUser, session: Session, settings: AppSettings
) -> Made:
    _, book, role = await find(session, Book, book_id, user.id, "member", lock=True)
    return await make(session, settings, user.id, role, book.team_id, book_id, None, body)


@router.post("/boards/{board_id}/automations", status_code=201)
async def make_board_automation(
    board_id: UUID, body: NewAutomation, user: CurrentUser, session: Session, settings: AppSettings
) -> Made:
    _, board, role = await find(session, Board, board_id, user.id, "member", lock=True)
    return await make(session, settings, user.id, role, board.team_id, None, board_id, body)


class Words(Strict):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/books/{book_id}/automations/describe", status_code=201)
async def describe_book_automation(
    book_id: UUID,
    body: Words,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Made:
    _, book, role = await find(session, Book, book_id, user.id, "member")
    return await describe(
        request, session, settings, user, book.team_id, role, book_id, None, body.text
    )


@router.post("/boards/{board_id}/automations/describe", status_code=201)
async def describe_board_automation(
    board_id: UUID,
    body: Words,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Made:
    _, board, role = await find(session, Board, board_id, user.id, "member")
    return await describe(
        request, session, settings, user, board.team_id, role, None, board_id, body.text
    )


@router.post("/automations/{automation_id}")
async def change_automation(
    automation_id: UUID,
    body: NewAutomation,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Made:
    """Changes the title, trigger, conditions or steps. The same checks and roles as making one."""
    automation, role = await reach(session, automation_id, user.id, "member", lock=True)
    return await change(session, settings, role, automation, body)


@router.post("/automations/{automation_id}/switch")
async def switch(automation_id: UUID, body: Switch, user: CurrentUser, session: Session) -> Shown:
    """Turns the automation on or off, and sets test mode. Only a member may do either."""
    automation, role = await reach(session, automation_id, user.id, "member", lock=True)
    owner_steps = any(step["kind"] in OWNER_STEPS for step in automation.steps)
    if body.turned_on and owner_steps and role != "owner":
        raise HTTPException(403, OWNER_TO_TURN_ON)
    if body.turned_on and not automation.turned_on:
        automation.turned_on_at = datetime.now(UTC)
    automation.turned_on = body.turned_on
    automation.test = body.test
    if body.turned_on:
        automation.failures = 0
    await session.commit()
    return shown(automation)


@router.delete("/automations/{automation_id}", status_code=204)
async def delete_automation(automation_id: UUID, user: CurrentUser, session: Session) -> None:
    await reach(session, automation_id, user.id, "member", lock=True)
    await session.execute(delete(Automation).where(Automation.id == automation_id))
    await session.commit()


@router.get("/automations/{automation_id}/runs")
async def list_runs(automation_id: UUID, user: CurrentUser, session: Session) -> list[RunShown]:
    await reach(session, automation_id, user.id, "viewer")
    rows = await session.scalars(
        select(AutomationRun)
        .where(AutomationRun.automation_id == automation_id)
        .order_by(AutomationRun.created_at.desc(), AutomationRun.id)
        .limit(RUNS_SHOWN)
    )
    return [RunShown.model_validate(row, from_attributes=True) for row in rows]


@router.post("/automation-stops", status_code=204)
async def stop_emails(body: StopIn, session: Session) -> None:
    """Stops one automation's emails to the address of the link. No sign-in: the link is the key."""
    row = await session.scalar(
        select(AutomationStop)
        .where(AutomationStop.token_hash == digest(body.token))
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, NO_LINK)
    row.stopped_at = datetime.now(UTC)
    await session.commit()


@router.get("/notices")
async def list_notices(user: CurrentUser, session: Session) -> list[NoticeShown]:
    rows = await session.scalars(
        select(Notice)
        .where(Notice.user_id == user.id)
        .order_by(Notice.created_at.desc(), Notice.id)
        .limit(RUNS_SHOWN)
    )
    return [NoticeShown.model_validate(row, from_attributes=True) for row in rows]


@router.post("/notices/{notice_id}/read", status_code=204)
async def read_notice(notice_id: UUID, user: CurrentUser, session: Session) -> None:
    found = await session.scalar(
        update(Notice)
        .where(Notice.id == notice_id, Notice.user_id == user.id)
        .values(read_at=func.coalesce(Notice.read_at, func.now()))
        .returning(Notice.id)
    )
    if found is None:
        raise HTTPException(404, NO_NOTICE)
    await session.commit()

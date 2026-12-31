"""Saving an automation: its shape as the app sends it, and the checks before it is kept."""

import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations.checks import check_body
from app.automations.shapes import NewAutomation
from app.automations.web import seal
from app.config import Settings
from app.models import Automation, AutomationRun
from app.teams import Role

PER_SCOPE = 50
FULL = f"A book or board holds {PER_SCOPE} automations. Delete some first."


class Shown(BaseModel):
    id: UUID
    title: str
    book_id: UUID | None
    board_id: UUID | None
    turned_on: bool
    test: bool
    trigger: dict[str, Any]
    conditions: dict[str, Any] | None
    steps: list[dict[str, Any]]
    failures: int
    created_at: datetime


def shown(row: Automation) -> Shown:
    return Shown(
        id=row.id,
        title=row.title,
        book_id=row.book_id,
        board_id=row.board_id,
        turned_on=row.turned_on,
        test=row.test,
        trigger=row.trigger,
        conditions=row.conditions,
        steps=row.steps,
        failures=row.failures,
        created_at=row.created_at,
    )


class Made(Shown):
    """The new automation. `secret` is shown once: it signs the web address steps."""

    secret: str | None = None


def scope_of(book_id: UUID | None, board_id: UUID | None) -> ColumnElement[bool]:
    if book_id is not None:
        return Automation.book_id == book_id
    return Automation.board_id == board_id


async def make(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    role: Role,
    team_id: UUID,
    book_id: UUID | None,
    board_id: UUID | None,
    body: NewAutomation,
) -> Made:
    """Checks the body and saves the automation in test mode, turned off. Commits."""
    held = await session.scalar(select(func.count()).where(scope_of(book_id, board_id)))
    if (held or 0) >= PER_SCOPE:
        raise HTTPException(409, FULL)
    await check_body(session, team_id, role == "owner", book_id, board_id, body)
    secret = secrets.token_urlsafe(32) if any(s.kind == "web" for s in body.steps) else None
    row = Automation(
        id=uuid4(),
        team_id=team_id,
        book_id=book_id,
        board_id=board_id,
        made_by=user_id,
        title=body.title,
        turned_on=False,
        test=True,
        trigger=body.trigger.model_dump(mode="json"),
        conditions=body.conditions,
        steps=[step.model_dump(mode="json") for step in body.steps],
        secret=None if secret is None else seal(settings, secret),
        failures=0,
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.commit()
    return Made(**shown(row).model_dump(), secret=secret)


async def change(
    session: AsyncSession,
    settings: Settings,
    role: Role,
    automation: Automation,
    body: NewAutomation,
) -> Made:
    """Checks the body and saves it over the automation. A new trigger, condition or step sends it
    back to test mode and drops the runs still queued. The secret stays. Commits."""
    await check_body(
        session,
        automation.team_id,
        role == "owner",
        automation.book_id,
        automation.board_id,
        body,
    )
    trigger = body.trigger.model_dump(mode="json")
    steps = [step.model_dump(mode="json") for step in body.steps]
    rules_changed = (
        trigger != automation.trigger
        or body.conditions != automation.conditions
        or steps != automation.steps
    )
    automation.title = body.title
    automation.trigger = trigger
    automation.conditions = body.conditions
    automation.steps = steps
    secret = None
    if automation.secret is None and any(step.kind == "web" for step in body.steps):
        secret = secrets.token_urlsafe(32)
        automation.secret = seal(settings, secret)
    if rules_changed:
        automation.test = True
        await session.execute(
            delete(AutomationRun).where(
                AutomationRun.automation_id == automation.id, AutomationRun.state == "queued"
            )
        )
    await session.commit()
    return Made(**shown(automation).model_dump(), secret=secret)

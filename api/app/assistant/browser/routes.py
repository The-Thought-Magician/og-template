"""The owner's list of sites for the assistant's browser. Only the owner may add or remove one,
and every route answers 404 to anyone else."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select

from app.assistant.access import Owner
from app.assistant.browser.driver import driver_for
from app.assistant.browser.policy import site_host
from app.db import Session
from app.models import AssistantSite

router = APIRouter(prefix="/api/assistant/browser")
LIMIT = 50


class Site(BaseModel):
    host: str
    created_at: datetime


class Browser(BaseModel):
    # On when the browser is set up, running when Chrome answers at its address right now.
    on: bool
    running: bool
    sites: list[Site]


class NewSite(BaseModel):
    address: Annotated[str, StringConstraints(max_length=2000)]


def _site(row: AssistantSite) -> Site:
    return Site(host=row.host, created_at=row.created_at)


@router.get("")
async def overview(user: Owner, request: Request, session: Session) -> Browser:
    driver = driver_for(request.app.state.settings)
    rows = await session.scalars(
        select(AssistantSite)
        .where(AssistantSite.user_id == user.id)
        .order_by(AssistantSite.created_at, AssistantSite.host)
    )
    return Browser(
        on=driver is not None,
        running=driver is not None and await driver.running(),
        sites=[_site(row) for row in rows],
    )


@router.post("/sites", status_code=201)
async def add_site(body: NewSite, user: Owner, session: Session) -> Site:
    try:
        host = site_host(body.address)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if await session.get(AssistantSite, (user.id, host)) is not None:
        raise HTTPException(409, "That site is already on the list.")
    count = await session.scalar(
        select(func.count()).select_from(AssistantSite).where(AssistantSite.user_id == user.id)
    )
    if count is not None and count >= LIMIT:
        raise HTTPException(409, f"There are {LIMIT} sites already. Remove one first.")
    row = AssistantSite(user_id=user.id, host=host)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _site(row)


@router.delete("/sites/{host}", status_code=204)
async def remove_site(host: str, user: Owner, session: Session) -> None:
    row = await session.get(AssistantSite, (user.id, host.lower()))
    if row is None:
        raise HTTPException(404, "Not Found")
    await session.delete(row)
    await session.commit()

"""The store's API. Owner only: anyone else gets the same 404 as for a missing page.

Every call reads or writes one row at a time. The status of an install is shown as it is
saved. A secret is in one answer only: the passwords call, which is never cached and never logged.
"""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.engine import Result
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.base import Executable
from starlette.types import ExceptionHandler

from app.assistant.access import Owner, is_owner
from app.auth import Token, current_user
from app.config import AppSettings
from app.db import Session
from app.store import catalogue, lifecycle, plan
from app.store.catalogue import App
from app.store.driver import Driver, OffDriver
from app.store.recipes import Recipe, recipe_for
from app.store.refusal import Refused
from app.store.settings_store import store_settings
from app.store.tables_store import LIVE, StoreApp

router = APIRouter(prefix="/api/store")
SLUG = r"^[a-z0-9][a-z0-9._-]{0,60}$"
NOT_YET = "No install recipe is checked for this app yet, so it cannot be installed."
NOT_FOUND = "Not Found"
FRONT_LABEL = "Open"
# A lock that is not free within this time is refused, so no request waits for ever.
LOCK_WAIT = text("SET LOCAL lock_timeout = '5s'")
# One request at a time counts installs and memory, so two cannot both pass the checks.
STORE_LOCK = text("SELECT pg_advisory_xact_lock(hashtext('store_apps'))")
LOCK_NOT_AVAILABLE = "55P03"  # PostgreSQL's code for a lock that was not free in time
NO_STORE = {"Cache-Control": "no-store"}


class AppOut(BaseModel):
    slug: str
    name: str
    group: str
    licences: list[str]
    source: str
    what: str
    installable: bool
    # Why an app cannot be installed, as one plain sentence. None when it can be installed.
    why: str | None


class Page(BaseModel):
    apps: list[AppOut]
    # Give this as `after` to get the next page. None at the end.
    next: str | None


class NewInstall(BaseModel):
    slug: str = Field(pattern=SLUG)


class Address(BaseModel):
    # The words the screen shows for the address, such as "Open" or the recipe's second label.
    label: str
    # An address on 127.0.0.1 only, so only this machine reaches it.
    url: str


class InstalledOut(BaseModel):
    id: UUID
    slug: str
    name: str
    status: str
    services: list[str]
    volumes: list[str]
    images: list[str]
    # Service name -> port on 127.0.0.1. Only these ports are open, and only to this machine.
    ports: dict[str, int]
    # The addresses the owner opens: the front service, then the second one when the recipe has it.
    addresses: list[Address]
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class InstallOut(InstalledOut):
    # One plain sentence for the owner after the first install. It never holds a secret.
    first_login: str | None = None


class InstalledPage(BaseModel):
    apps: list[InstalledOut]


class SecretsOut(BaseModel):
    # Each secret made at install, by its name. Shown on request only.
    secrets: dict[str, str]


def shown_app(app: App) -> AppOut:
    installable = recipe_for(app.slug) is not None
    why = None if installable else (app.why or NOT_YET)
    return AppOut(
        slug=app.slug,
        name=app.name,
        group=app.group,
        licences=list(app.licences),
        source=app.source,
        what=app.what,
        installable=installable,
        why=why,
    )


def address(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def addresses_of(row: StoreApp) -> list[Address]:
    """The front address, then the second one when the recipe has one and its service is up."""
    recipe = recipe_for(row.slug)
    if recipe is None:
        return []
    found = (
        [Address(label=FRONT_LABEL, url=address(row.ports[recipe.front]))]
        if recipe.front in row.ports
        else []
    )
    if recipe.second is not None and recipe.second in row.ports:
        found.append(Address(label=recipe.second_label, url=address(row.ports[recipe.second])))
    return found


def shown(row: StoreApp) -> InstalledOut:
    return InstalledOut(
        id=row.id,
        slug=row.slug,
        name=row.name,
        status=row.status,
        services=list(row.services),
        volumes=list(row.volumes),
        images=list(row.images),
        ports=dict(row.ports),
        addresses=addresses_of(row),
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def visible_to(
    sessions: async_sessionmaker[AsyncSession], settings: AppSettings, token: Token
) -> bool:
    """True only for the owner while the store is on. Anyone else is told nothing, not even that it
    exists."""
    if not store_settings().store_enabled or not settings.assistant_owner:
        return False
    async with sessions() as session:
        try:
            user = await current_user(session, token)
        except HTTPException:
            return False
    return is_owner(user, settings)


def driver_of(request: Request) -> Driver:
    driver: Driver | None = getattr(request.app.state, "container_driver", None)
    return driver if driver is not None else OffDriver()


async def live_rows(session: Session) -> list[StoreApp]:
    stmt = select(StoreApp).where(StoreApp.status.in_(LIVE)).order_by(StoreApp.created_at)
    return list((await session.scalars(stmt)).all())


async def last_removed(session: Session, slug: str) -> StoreApp | None:
    stmt = (
        select(StoreApp)
        .where(StoreApp.slug == slug, StoreApp.status == "removed")
        .order_by(StoreApp.updated_at.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


async def locked(session: Session, statement: Executable) -> Result[Any]:
    """Runs a statement that takes a lock. A lock not free in time is a plain refusal."""
    await session.execute(LOCK_WAIT)
    try:
        return await session.execute(statement)
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE:
            raise Refused(lifecycle.BUSY_SENTENCE) from error
        raise


async def take_store_lock(session: Session) -> None:
    """Held until the action commits, so the count and memory checks see each other's installs."""
    await locked(session, STORE_LOCK)


async def one(session: Session, row_id: UUID) -> StoreApp:
    stmt = (
        select(StoreApp).where(StoreApp.id == row_id, StoreApp.status.in_(LIVE)).with_for_update()
    )
    row = (await locked(session, stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return row


async def answer(session: Session, row: StoreApp) -> InstalledOut:
    # The action saved the row and ended its transaction, so read it again before it is shown.
    await session.refresh(row)
    return shown(row)


def recipe_or_refuse(slug: str) -> Recipe:
    recipe = recipe_for(slug)
    if recipe is None:
        raise Refused(NOT_YET)
    return recipe


@router.get("/catalogue", response_model=Page)
async def catalogue_page(
    user: Owner,
    group: str | None = None,
    q: str | None = Query(default=None, max_length=80),
    after: str | None = Query(default=None, max_length=61),
    limit: int = Query(default=50, ge=1, le=100),
) -> Page:
    try:
        found, next_slug = catalogue.listing(group, q, after, limit)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Page(apps=[shown_app(app) for app in found], next=next_slug)


@router.get("/catalogue/{slug}", response_model=AppOut)
async def catalogue_one(slug: str, user: Owner) -> AppOut:
    app = catalogue.find(slug)
    if app is None:
        raise HTTPException(404, NOT_FOUND)
    return shown_app(app)


@router.get("/installed", response_model=InstalledPage)
async def installed(user: Owner, session: Session) -> InstalledPage:
    return InstalledPage(apps=[shown(row) for row in await live_rows(session)])


@router.post("/installed", status_code=201, response_model=InstallOut)
async def install_app(
    body: NewInstall, user: Owner, session: Session, request: Request
) -> InstallOut:
    app = catalogue.find(body.slug)
    if app is None:
        raise HTTPException(404, NOT_FOUND)
    recipe = recipe_or_refuse(app.slug)
    await take_store_lock(session)
    live = await live_rows(session)
    if any(row.slug == app.slug for row in live):
        raise Refused(lifecycle.TAKEN)
    previous = await last_removed(session, app.slug)
    row = await lifecycle.install(
        session, driver_of(request), app, recipe, live, previous, store_settings()
    )
    made = await answer(session, row)
    return InstallOut(**made.model_dump(), first_login=recipe.first_login)


@router.post("/installed/{row_id}/secrets", response_model=SecretsOut)
async def reveal_secrets(
    row_id: UUID, user: Owner, session: Session, response: Response
) -> SecretsOut:
    """Shows the secrets made at install once more, to the owner who asks. Never cached, never
    logged."""
    stmt = select(StoreApp).where(StoreApp.id == row_id, StoreApp.status.in_(LIVE))
    row = (await session.scalars(stmt)).one_or_none()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    if not row.sealed_secrets:
        raise Refused("The secrets of this app are gone. Remove it and install it again.")
    for name, value in NO_STORE.items():
        response.headers[name] = value
    key = store_settings().store_key.get_secret_value()
    return SecretsOut(secrets=plan.open_secrets(key, row.sealed_secrets))


@router.post("/installed/{row_id}/update", response_model=InstalledOut)
async def update_app(row_id: UUID, user: Owner, session: Session, request: Request) -> InstalledOut:
    row = await one(session, row_id)
    recipe = recipe_or_refuse(row.slug)
    await take_store_lock(session)
    others = [other for other in await live_rows(session) if other.id != row.id]
    row = await lifecycle.update(session, driver_of(request), row, recipe, others, store_settings())
    return await answer(session, row)


@router.post("/installed/{row_id}/stop", response_model=InstalledOut)
async def stop_app(row_id: UUID, user: Owner, session: Session, request: Request) -> InstalledOut:
    row = await one(session, row_id)
    row = await lifecycle.stop(session, driver_of(request), row)
    return await answer(session, row)


@router.post("/installed/{row_id}/start", response_model=InstalledOut)
async def start_app(row_id: UUID, user: Owner, session: Session, request: Request) -> InstalledOut:
    row = await one(session, row_id)
    await take_store_lock(session)
    others = [other for other in await live_rows(session) if other.id != row.id]
    row = await lifecycle.start(session, driver_of(request), row, others, store_settings())
    return await answer(session, row)


@router.delete("/installed/{row_id}", response_model=InstalledOut)
async def remove_app(
    row_id: UUID,
    user: Owner,
    session: Session,
    request: Request,
    erase_data: bool = False,
) -> InstalledOut:
    """Removes the app. Its data and secrets are kept unless `erase_data` is true."""
    row = await one(session, row_id)
    row = await lifecycle.remove(session, driver_of(request), row, erase_data)
    return await answer(session, row)


async def _refused(request: Request, error: Refused) -> JSONResponse:
    return JSONResponse({"detail": error.message}, status_code=error.status)


def register(app: FastAPI) -> None:
    """Shows a refusal as its plain sentence with its status. Called once at start."""
    # Registered for Refused only, so the handler always gets one; the type is widened here.
    app.add_exception_handler(Refused, cast(ExceptionHandler, _refused))

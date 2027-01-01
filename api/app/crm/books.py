"""CRMs: a team's books made with People, Companies and Deals, and how each one is read."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.crm.currency import shown
from app.crm.sample import BOOK_COLOUR, CHANCES, COLUMN_ROLES, TABLE_ROLES, crm_sample
from app.crm.scope import stage_choices
from app.db import Session
from app.inputs import Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, CrmBook, TableColumn
from app.tables.book_make import make_book
from app.tables.books import BOOKS_PER_TEAM, books_held
from app.teams import find_team

router = APIRouter(prefix="/api")


class NewCrm(BaseModel):
    title: Title
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class CrmOut(BaseModel):
    id: UUID
    book_id: UUID
    team_id: UUID
    title: str
    currency: str
    role: str
    roles: dict[str, str]
    chances: dict[str, int]
    stale_days: int


async def roles_of(session: AsyncSession, book_id: UUID) -> dict[str, str]:
    """The ids of the three tables and of the columns with a meaning, by their role names."""
    found = await session.execute(
        select(BookTable.title, BookTable.id, TableColumn.title, TableColumn.id)
        .outerjoin(TableColumn, TableColumn.table_id == BookTable.id)
        .where(BookTable.book_id == book_id)
    )
    roles: dict[str, str] = {}
    for table_title, table_id, column_title, column_id in found.all():
        if table_title in TABLE_ROLES:
            roles[TABLE_ROLES[table_title]] = str(table_id)
        if column_title is not None and (table_title, column_title) in COLUMN_ROLES:
            roles[COLUMN_ROLES[(table_title, column_title)]] = str(column_id)
    return roles


def crm_out(crm: CrmBook, book: Book, role: str) -> CrmOut:
    return CrmOut(
        id=crm.id,
        book_id=book.id,
        team_id=book.team_id,
        title=book.title,
        currency=crm.currency,
        role=role,
        roles=crm.roles,
        chances=crm.chances,
        stale_days=crm.stale_days,
    )


@router.post("/teams/{team_id}/crm", status_code=201)
async def create_crm(
    team_id: UUID,
    body: NewCrm,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> CrmOut:
    _, role = await find_team(session, team_id, user.id, "member", lock=True)
    if await books_held(session, team_id, template=False) >= BOOKS_PER_TEAM:
        raise HTTPException(409, f"A team holds {BOOKS_PER_TEAM} books.")
    decimals, sign = shown(body.currency)
    book = await make_book(
        session, settings, team_id, user.id, body.title, BOOK_COLOUR, crm_sample(decimals, sign)
    )
    roles = await roles_of(session, book.id)
    ids = {choice["name"]: choice["id"] for choice in await stage_choices(session, roles)}
    roles["deals.won"] = ids["Won"]
    roles["deals.lost"] = ids["Lost"]
    crm = CrmBook(
        book_id=book.id,
        currency=body.currency,
        roles=roles,
        chances={ids[name]: chance for name, chance in CHANCES.items()},
    )
    session.add(crm)
    await session.commit()
    tell(team_id, book.id)
    return crm_out(crm, book, role)


@router.get("/teams/{team_id}/crm")
async def list_crms(team_id: UUID, user: CurrentUser, session: Session) -> list[CrmOut]:
    _, role = await find_team(session, team_id, user.id, "viewer")
    found = await session.execute(
        select(CrmBook, Book)
        .join(Book, Book.id == CrmBook.book_id)
        .where(Book.team_id == team_id)
        .order_by(CrmBook.created_at, CrmBook.id)
    )
    return [crm_out(crm, book, role) for crm, book in found.all()]


@router.get("/crm/{crm_id}")
async def show_crm(crm_id: UUID, user: CurrentUser, session: Session) -> CrmOut:
    crm, book, role = await find(session, CrmBook, crm_id, user.id, "viewer")
    return crm_out(crm, book, role)

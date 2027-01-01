"""Each user's files. The bytes go straight between the browser and the storage.

`uv run python -m app.files` removes what is left over: uploads never finished, deleted files
and the files of deleted accounts. Run it every hour, or let the job worker do it: see
docs/jobs.md.
"""

import asyncio
import logging
import re
import sys
from collections.abc import Awaitable
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth import CurrentUser, lock_user, readable
from app.config import AppSettings, Settings
from app.db import Session
from app.live_changes import BookTeller, Teller
from app.models import (
    Board,
    Book,
    BookTable,
    Card,
    CardFile,
    File,
    FormUpload,
    RowFile,
    TableColumn,
    User,
)
from app.platforms import PlatformError, connect
from app.platforms.storage import Storage

router = APIRouter(prefix="/api/files")
logger = logging.getLogger(__name__)

# An upload must start within this time. It may take longer to end.
UPLOAD_LIFETIME = timedelta(minutes=10)
DOWNLOAD_LIFETIME = timedelta(minutes=5)
# Long enough for a slow upload to end, so the object is there to remove.
KEPT = timedelta(days=1)

NOT_FOUND = "That file does not exist."
# A file that was deleted, or whose account was, is on no card or cell.
ATTACHED = (File.state == "ready") & File.user_id.is_not(None)
PLAIN_TYPE = re.compile(r"[a-z0-9.+_-]+/[a-z0-9.+_-]+", re.ASCII)


class NewFile(BaseModel):
    name: Annotated[str, AfterValidator(readable)] = Field(max_length=255)
    size: int = Field(ge=0)
    type: str


class StoredFile(BaseModel):
    id: UUID
    name: str
    size: int
    type: str
    created_at: datetime


class UploadRequest(BaseModel):
    url: str
    headers: dict[str, str]


class Started(BaseModel):
    file: StoredFile
    upload: UploadRequest


class Files(BaseModel):
    files: list[StoredFile]
    used_bytes: int
    max_total_bytes: int
    max_file_bytes: int


class Download(BaseModel):
    url: str


def shown(row: File) -> StoredFile:
    return StoredFile(
        id=row.id,
        name=row.name,
        size=row.size,
        type=row.content_type,
        created_at=row.created_at,
    )


def megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):g} MB"


def storage_of(request: Request) -> Storage:
    return request.app.state.storage


def report(error: PlatformError) -> None:
    logger.warning(
        "Storage failed: platform=%s status=%s code=%s",
        error.platform,
        error.http_status,
        error.code,
    )


async def ask[T](work: Awaitable[T]) -> T:
    try:
        return await work
    except PlatformError as error:
        report(error)
        raise HTTPException(502, "Storage did not answer. Try again.") from None


async def try_delete(storage: Storage, key: str) -> bool:
    try:
        await storage.delete(key)
    except PlatformError as error:
        report(error)
        return False
    return True


async def own_file(session: AsyncSession, user: User, file_id: UUID, *states: str) -> File:
    """Locks the row. Another user's file is the same as no file."""
    row = await session.scalar(
        select(File)
        .where(File.id == file_id, File.user_id == user.id, File.state.in_(states))
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return row


async def check_room(session: AsyncSession, user: User, settings: Settings, size: int) -> None:
    live = File.state != "deleted"
    # An upload address still works after its file is deleted, so new files are counted again.
    recent = File.created_at > func.now() - UPLOAD_LIFETIME
    count, used, lately = (
        await session.execute(
            select(
                func.count().filter(live),
                func.coalesce(func.sum(File.size).filter(live), 0),
                func.coalesce(func.sum(File.size).filter(recent), 0),
            ).where(File.user_id == user.id)
        )
    ).one()
    if count >= settings.user_max_files:
        raise HTTPException(409, f"You have {count} files, the most allowed. Delete one first.")
    if used + size > settings.user_max_bytes:
        raise HTTPException(409, "Not enough space. Delete a file and try again.")
    if lately + size > settings.user_max_bytes:
        raise HTTPException(429, "You uploaded a lot just now. Try again in 10 minutes.")


@router.get("")
async def list_files(user: CurrentUser, session: Session, settings: AppSettings) -> Files:
    rows = await session.scalars(
        select(File)
        .where(File.user_id == user.id, File.state == "ready")
        .order_by(File.created_at.desc())
    )
    files = [shown(row) for row in rows]
    return Files(
        files=files,
        used_bytes=sum(file.size for file in files),
        max_total_bytes=settings.user_max_bytes,
        max_file_bytes=settings.file_max_bytes,
    )


@router.post("", status_code=201)
async def start_upload(
    body: NewFile,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Started:
    if body.size > settings.file_max_bytes:
        limit = megabytes(settings.file_max_bytes)
        raise HTTPException(413, f"This file is too large. The limit is {limit}.")
    # The account row is locked, so parallel uploads are counted one by one.
    await lock_user(session, User.id == user.id)
    await check_room(session, user, settings, body.size)
    content_type = body.type.lower()
    if len(content_type) > 127 or not PLAIN_TYPE.fullmatch(content_type):
        content_type = "application/octet-stream"
    file_id = uuid4()
    row = File(
        id=file_id,
        user_id=user.id,
        # Never the user's name for it: a key we made cannot point anywhere else.
        key=f"files/{user.id}/{file_id}",
        name=body.name,
        content_type=content_type,
        size=body.size,
        state="pending",
    )
    upload = await ask(
        storage_of(request).upload_address(row.key, row.size, content_type, UPLOAD_LIFETIME)
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return Started(file=shown(row), upload=UploadRequest(url=upload.url, headers=upload.headers))


@router.post("/{file_id}/finish")
async def finish_upload(
    file_id: UUID, request: Request, user: CurrentUser, session: Session
) -> StoredFile:
    storage = storage_of(request)
    row = await own_file(session, user, file_id, "pending", "ready")
    if row.state == "ready":
        return shown(row)
    info = await ask(storage.info(row.key))
    if info is None:
        raise HTTPException(409, "The upload did not arrive. Try again.")
    # Not every platform can hold an upload to what was asked, so it is checked here.
    if (info.size, info.content_type.partition(";")[0].lower()) != (row.size, row.content_type):
        row.state = "deleted"
        await session.commit()
        await try_delete(storage, row.key)
        raise HTTPException(400, "The upload is not the file you chose. It was removed.")
    row.state = "ready"
    await session.commit()
    await request.app.state.live.changed(user.id, "files", row.id)
    return shown(row)


@router.get("/{file_id}/download")
async def download(
    file_id: UUID, request: Request, user: CurrentUser, session: Session
) -> Download:
    row = await own_file(session, user, file_id, "ready")
    url = await ask(storage_of(request).download_address(row.key, row.name, DOWNLOAD_LIFETIME))
    return Download(url=url)


@router.delete("/{file_id}", status_code=204)
async def delete_file(
    file_id: UUID,
    request: Request,
    user: CurrentUser,
    session: Session,
    tell: Teller,
    book_tell: BookTeller,
) -> None:
    row = await own_file(session, user, file_id, "pending", "ready")
    row.state = "deleted"
    # It leaves every card it is on.
    cards = select(CardFile.card_id).where(CardFile.file_id == file_id)
    on = await session.execute(
        select(Board.team_id, Card.board_id)
        .join(Board, Board.id == Card.board_id)
        .where(Card.id.in_(cards))
        .distinct()
    )
    boards = list(on)
    # Rows of books leave too; the books' pages are told below.
    rows = select(Book.team_id, Book.id).distinct()
    rows = rows.join(BookTable, BookTable.book_id == Book.id)
    rows = rows.join(TableColumn, TableColumn.table_id == BookTable.id)
    rows = rows.join(RowFile, RowFile.column_id == TableColumn.id).where(RowFile.file_id == file_id)
    books = list(await session.execute(rows))
    await session.execute(delete(CardFile).where(CardFile.file_id == file_id))
    await session.execute(delete(RowFile).where(RowFile.file_id == file_id))
    await session.commit()
    for team_id, board_id in boards:
        tell(team_id, board_id)
    for team_id, book_id in books:
        book_tell(team_id, book_id)
    await request.app.state.live.changed(user.id, "files", row.id)
    # If this fails, the command removes the object later.
    await try_delete(storage_of(request), row.key)


async def clean(sessions: async_sessionmaker[AsyncSession], storage: Storage) -> int:
    """Return how many objects could not be deleted. Their rows are kept for the next run."""
    old = File.created_at < func.now() - KEPT
    # A visitor's file that no answer took is left over a day after it was sent.
    waiting = File.id.in_(select(FormUpload.file_id))
    leftover = or_(
        File.state == "deleted",
        File.user_id.is_(None),
        and_(File.state == "pending", old),
        and_(waiting, old),
    )
    async with sessions() as session:
        ids = list(await session.scalars(select(File.id).where(leftover)))
    failed = 0
    for file_id in ids:
        async with sessions.begin() as session:
            found = (
                await session.execute(
                    select(File, old).where(File.id == file_id, leftover).with_for_update()
                )
            ).one_or_none()
            if found is None:
                continue
            row, is_old = found
            if not await try_delete(storage, row.key):
                failed += 1
            # A young row stays: its upload address may still be used to put the object back.
            elif is_old:
                await session.delete(row)
    return failed


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    if not settings.storage_provider:
        raise SystemExit("Set STORAGE_PROVIDER first.")
    engine = create_async_engine(settings.database_url)
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            storage = connect("storage", settings.storage_provider, http, Storage)
            failed = await clean(async_sessionmaker(engine), storage)
    finally:
        await engine.dispose()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""Files in a file cell of a row: attached, downloaded and detached as on cards.

The files routes exist only when files are on.
"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.files import ATTACHED, DOWNLOAD_LIFETIME, NOT_FOUND, Download, ask, own_file, storage_of
from app.live_changes import BookTeller
from app.models import File, RowFile, TableColumn, TableRow
from app.tables.history import record, state_of
from app.tables.shape import context_for

files_router = APIRouter(prefix="/api")

FILES_PER_CELL = 20
NOT_A_FILE_COLUMN = "Pick a file column of this row's table."


class Attach(BaseModel):
    file_id: UUID


async def file_column(session: AsyncSession, row: TableRow, column_id: UUID) -> TableColumn:
    column = await session.scalar(
        select(TableColumn).where(TableColumn.id == column_id, TableColumn.table_id == row.table_id)
    )
    if column is None or column.kind != "file":
        raise HTTPException(422, NOT_A_FILE_COLUMN)
    return column


@files_router.post("/rows/{row_id}/files/{column_id}", status_code=204)
async def attach_file(
    row_id: UUID,
    column_id: UUID,
    body: Attach,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> None:
    row, book, _ = await find(session, TableRow, row_id, user.id, "member", lock=True)
    column = await file_column(session, row, column_id)
    try:
        # Locks the file, so it cannot be deleted while it is being attached.
        file = await own_file(session, user, body.file_id, "ready")
    except HTTPException:
        raise HTTPException(422, NOT_FOUND) from None
    context = await context_for(session, row.table_id)
    before = await state_of(session, context, [column], [row])
    if await session.get(RowFile, (column.id, row.id, file.id)) is None:
        held = await session.scalar(
            select(func.count()).where(RowFile.column_id == column.id, RowFile.row_id == row.id)
        )
        if (held or 0) >= FILES_PER_CELL:
            raise HTTPException(409, f"A cell holds {FILES_PER_CELL} files.")
        session.add(RowFile(column_id=column.id, row_id=row.id, file_id=file.id))
        row.updated_at = datetime.now(UTC)
    await session.flush()
    await record(session, context, [column], [row], before, user.id)
    await session.commit()
    tell(book.team_id, book.id)


@files_router.get("/rows/{row_id}/files/{column_id}/{file_id}/download")
async def download_file(
    row_id: UUID,
    column_id: UUID,
    file_id: UUID,
    request: Request,
    user: CurrentUser,
    session: Session,
) -> Download:
    await find(session, TableRow, row_id, user.id, "viewer")
    file = await session.scalar(
        select(File)
        .join(RowFile, RowFile.file_id == File.id)
        .where(
            RowFile.row_id == row_id,
            RowFile.column_id == column_id,
            File.id == file_id,
            ATTACHED,
        )
    )
    if file is None:
        raise HTTPException(404, NOT_FOUND)
    storage = storage_of(request)
    url = await ask(storage.download_address(file.key, file.name, DOWNLOAD_LIFETIME))
    return Download(url=url)


@files_router.delete("/rows/{row_id}/files/{column_id}/{file_id}", status_code=204)
async def detach_file(
    row_id: UUID,
    column_id: UUID,
    file_id: UUID,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> None:
    row, book, _ = await find(session, TableRow, row_id, user.id, "member", lock=True)
    link = await session.get(RowFile, (column_id, row.id, file_id))
    if link is None:
        raise HTTPException(404, NOT_FOUND)
    column = await session.get(TableColumn, column_id)
    assert column is not None
    context = await context_for(session, row.table_id)
    before = await state_of(session, context, [column], [row])
    await session.delete(link)
    row.updated_at = datetime.now(UTC)
    await session.flush()
    await record(session, context, [column], [row], before, user.id)
    await session.commit()
    tell(book.team_id, book.id)

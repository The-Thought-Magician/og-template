"""Files a visitor sends with a form app. The file goes straight to the storage, as a member's does,
and counts toward the storage limit of the team's oldest owner. An answer takes the files it names;
one that nothing takes is removed a day after it was sent, by the clean-up of files.

A file is kept only when its first bytes fit its kind, so a file with a false name is not kept.
Members download it through the route of the table, always as an attachment.
"""

import secrets
from typing import Annotated, Any
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import lock_user, readable
from app.boards.share import NO_STORE, TOKEN_BYTES, Token, digest
from app.config import AppSettings
from app.db import Session
from app.files import (
    DOWNLOAD_LIFETIME,
    UPLOAD_LIFETIME,
    UploadRequest,
    ask,
    check_room,
    storage_of,
    try_delete,
)
from app.forms_app.design import Key, questions_of
from app.forms_app.state import address_key
from app.models import File, FormUpload, Team, TeamMember, User
from app.platforms.storage import Storage
from app.tables.form_send import NO_FORM, reach
from app.usage import today

router = APIRouter(prefix="/api")

FILE_MAX_BYTES = 10 * 1024 * 1024
UPLOADS_A_DAY = 200
UPLOADS_PER_MINUTE = 10
# The kinds a visitor may send, by the type they are sent as. Nothing else: never html or svg.
KINDS = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "text/plain": "txt",
    "text/csv": "csv",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}
ZIP = b"PK\x03\x04"
# The first bytes of the kinds that have a fixed start. Text has none: it has no zero byte.
STARTS: dict[str, tuple[bytes, ...]] = {
    "pdf": (b"%PDF",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "docx": (ZIP,),
    "xlsx": (ZIP,),
}
HEAD_BYTES = 16
NOT_A_QUESTION = "Pick a file question of this form."
NOT_A_KIND = "Send a pdf, png, jpg, webp, txt, csv, docx or xlsx file."
TOO_BIG = "A file is at most 10 MB."
TOO_FAST = "You sent files too fast. Try again in a minute."
FULL = "This form takes no more files."
NO_FILE = "That file does not exist."
UNDELIVERED = "The upload did not arrive. Try again."
NOT_THE_FILE = "The upload is not the file you chose. It was removed."
NOT_THAT_KIND = "That file is not the kind it was sent as. It was removed."
STORAGE_DOWN = "Storage did not answer. Try again."

Name = Annotated[str, AfterValidator(readable), Field(max_length=255)]


class FileIn(BaseModel):
    token: Token
    question: Key
    name: Name
    size: int = Field(ge=0)
    type: str = Field(max_length=127)


class FileDone(BaseModel):
    token: Token
    id: UUID
    secret: str = Field(max_length=200)


class Sent(BaseModel):
    id: UUID
    # Shown once. The finish call needs it, and nothing else can finish this upload.
    secret: str
    upload: UploadRequest


def starts_as(content_type: str, head: bytes) -> bool:
    """Whether the first bytes of a file fit the kind it was sent as."""
    kind = KINDS.get(content_type, "")
    if kind == "webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if kind in ("txt", "csv"):
        return b"\x00" not in head
    return any(head.startswith(start) for start in STARTS.get(kind, ()))


def file_question(design: dict[str, Any], key: str) -> bool:
    return any(
        question["key"] == key and question["kind"] == "file" for question in questions_of(design)
    )


async def maker_of(session: AsyncSession, team_id: UUID) -> User:
    """The account whose storage limit the files of a form count toward: the oldest owner."""
    found = await session.execute(
        select(User)
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == team_id, TeamMember.role == "owner")
        .order_by(TeamMember.created_at, TeamMember.user_id)
        .limit(1)
    )
    return found.scalar_one()


async def first_bytes(http: httpx.AsyncClient, url: str) -> bytes:
    """The first bytes of a stored file, read through its download address."""
    try:
        response = await http.get(url, headers={"Range": f"bytes=0-{HEAD_BYTES - 1}"})
    except httpx.HTTPError:
        raise HTTPException(502, STORAGE_DOWN) from None
    if response.status_code not in (200, 206):
        raise HTTPException(502, STORAGE_DOWN)
    return response.content[:HEAD_BYTES]


async def discard(session: AsyncSession, storage: Storage, row: File, waiting: FormUpload) -> None:
    """Removes a file that was not what its upload said: its row, and its object."""
    row.state = "deleted"
    await session.delete(waiting)
    await session.commit()
    await try_delete(storage, row.key)


@router.post("/forms/file", status_code=201)
async def start_file(
    body: FileIn,
    request: Request,
    response: Response,
    session: Session,
    settings: AppSettings,
) -> Sent:
    """An upload address for a file a visitor sends to a file question of a form."""
    response.headers.update(NO_STORE)
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, _, team_id = found
    if "pages" not in form.design:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    if body.type not in KINDS:
        raise HTTPException(422, NOT_A_KIND)
    if not file_question(form.design, body.question):
        raise HTTPException(422, NOT_A_QUESTION)
    if body.size > FILE_MAX_BYTES:
        raise HTTPException(422, TOO_BIG)
    address = request.client.host if request.client else ""
    if not request.app.state.upload_limit.take(address_key(settings, "upload", address)):
        raise HTTPException(429, TOO_FAST)
    # The team, then the owner's account, as everywhere: the files count under these locks.
    await session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    maker = await maker_of(session, team_id)
    await lock_user(session, User.id == maker.id)
    sent_today = await session.scalar(
        select(func.count()).where(FormUpload.form_id == form.id, FormUpload.day == today())
    )
    if (sent_today or 0) >= UPLOADS_A_DAY:
        raise HTTPException(409, FULL)
    try:
        await check_room(session, maker, settings, body.size)
    except HTTPException:
        raise HTTPException(409, FULL) from None
    storage = storage_of(request)
    file_id = uuid4()
    row = File(
        id=file_id,
        user_id=maker.id,
        key=f"files/{maker.id}/{file_id}",
        name=body.name,
        content_type=body.type,
        size=body.size,
        state="pending",
    )
    upload = await ask(storage.upload_address(row.key, row.size, body.type, UPLOAD_LIFETIME))
    secret = secrets.token_urlsafe(TOKEN_BYTES)
    session.add(row)
    session.add(
        FormUpload(
            file_id=file_id,
            form_id=form.id,
            question=body.question,
            secret_hash=digest(secret),
            day=today(),
        )
    )
    await session.commit()
    return Sent(
        id=file_id,
        secret=secret,
        upload=UploadRequest(url=upload.url, headers=upload.headers),
    )


@router.post("/forms/file/finish", status_code=204)
async def finish_file(
    body: FileDone, request: Request, response: Response, session: Session
) -> None:
    """Checks an upload that has arrived: its size and type, and its first bytes against its kind.
    A file that is not what it was sent as is removed. A file finished again is left as it is."""
    response.headers.update(NO_STORE)
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, _, _ = found
    waiting = await session.scalar(
        select(FormUpload).where(FormUpload.file_id == body.id, FormUpload.form_id == form.id)
    )
    if waiting is None or waiting.secret_hash != digest(body.secret):
        raise HTTPException(404, NO_FILE, headers=NO_STORE)
    row = await session.scalar(select(File).where(File.id == body.id).with_for_update())
    if row is None or row.state == "deleted":
        raise HTTPException(404, NO_FILE, headers=NO_STORE)
    if row.state == "ready":
        return
    storage = storage_of(request)
    info = await ask(storage.info(row.key))
    if info is None:
        raise HTTPException(409, UNDELIVERED, headers=NO_STORE)
    if (info.size, info.content_type.partition(";")[0].lower()) != (row.size, row.content_type):
        await discard(session, storage, row, waiting)
        raise HTTPException(400, NOT_THE_FILE, headers=NO_STORE)
    url = await ask(storage.download_address(row.key, row.name, DOWNLOAD_LIFETIME))
    head = await first_bytes(request.app.state.http, url)
    if not starts_as(row.content_type, head):
        await discard(session, storage, row, waiting)
        raise HTTPException(400, NOT_THAT_KIND, headers=NO_STORE)
    row.state = "ready"
    await session.commit()

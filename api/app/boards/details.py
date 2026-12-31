"""What is inside a card: checklists, comments and files."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.activity import record
from app.boards.cards import ATTACHED, Item, Said, Steps
from app.boards.fields import Comment, Title
from app.boards.order import end_of, place
from app.boards.rules import checklists_finished, lock_team
from app.boards.updates import Teller
from app.db import Session
from app.files import DOWNLOAD_LIFETIME, NOT_FOUND, Download, ask, own_file, storage_of
from app.models import Card, CardComment, CardFile, CardLink, Checklist, ChecklistItem, File
from app.teams import NOT_ALLOWED

router = APIRouter(prefix="/api")
# Mounted only when files are on.
files_router = APIRouter(prefix="/api")

CHECKLISTS_PER_CARD = 20
ITEMS_PER_CHECKLIST = 100
FILES_PER_CARD = 50


class ChecklistTitle(BaseModel):
    title: Title


class NewItem(BaseModel):
    text: Title


class ItemChange(BaseModel):
    text: Title | None = None
    done: bool | None = None
    before: UUID | None = None


class Text(BaseModel):
    text: Comment


class Attach(BaseModel):
    file_id: UUID


@router.post("/cards/{card_id}/checklists", status_code=201)
async def create_checklist(
    card_id: UUID, body: ChecklistTitle, user: CurrentUser, session: Session, tell: Teller
) -> Steps:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    mine = Checklist.card_id == card_id
    if (await session.scalar(select(func.count()).where(mine)) or 0) >= CHECKLISTS_PER_CARD:
        raise HTTPException(409, f"A card holds {CHECKLISTS_PER_CARD} checklists.")
    row = Checklist(
        card_id=card_id, title=body.title, position=await end_of(session, Checklist, mine)
    )
    session.add(row)
    await record(session, card, user.id, "checklist_added", name=row.title)
    await session.commit()
    tell(board.team_id, board.id)
    return Steps(id=row.id, title=row.title, items=[])


@router.post("/checklists/{checklist_id}", status_code=204)
async def rename_checklist(
    checklist_id: UUID, body: ChecklistTitle, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, _ = await find(session, Checklist, checklist_id, user.id, "member", lock=True)
    row.title = body.title
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/checklists/{checklist_id}", status_code=204)
async def delete_checklist(
    checklist_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, _ = await find(session, Checklist, checklist_id, user.id, "member", lock=True)
    await session.delete(row)
    await session.commit()
    tell(board.team_id, board.id)


@router.post("/checklists/{checklist_id}/items", status_code=201)
async def create_item(
    checklist_id: UUID, body: NewItem, user: CurrentUser, session: Session, tell: Teller
) -> Item:
    _, board, _ = await find(session, Checklist, checklist_id, user.id, "member", lock=True)
    mine = ChecklistItem.checklist_id == checklist_id
    if (await session.scalar(select(func.count()).where(mine)) or 0) >= ITEMS_PER_CHECKLIST:
        raise HTTPException(409, f"A checklist holds {ITEMS_PER_CHECKLIST} items.")
    row = ChecklistItem(
        checklist_id=checklist_id,
        text=body.text,
        position=await end_of(session, ChecklistItem, mine),
    )
    session.add(row)
    await session.commit()
    tell(board.team_id, board.id)
    return Item(id=row.id, text=row.text, done=row.done)


@router.post("/items/{item_id}", status_code=204)
async def change_item(
    item_id: UUID, body: ItemChange, user: CurrentUser, session: Session, tell: Teller
) -> None:
    await lock_team(
        session,
        select(Card.board_id)
        .join(Checklist, Checklist.card_id == Card.id)
        .join(ChecklistItem, ChecklistItem.checklist_id == Checklist.id)
        .where(ChecklistItem.id == item_id),
    )
    row, board, _ = await find(session, ChecklistItem, item_id, user.id, "member", lock=True)
    was_done = row.done
    row.text = body.text or row.text
    if body.done is not None:
        row.done = body.done
    # A null moves it to the end; a missing field leaves it.
    if "before" in body.model_fields_set:
        mine = ChecklistItem.checklist_id == row.checklist_id
        await place(session, ChecklistItem, mine, item_id, body.before)
    if row.done and not was_done:
        await checklists_finished(session, board, row.checklist_id, user.id)
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/items/{item_id}", status_code=204)
async def delete_item(item_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    row, board, _ = await find(session, ChecklistItem, item_id, user.id, "member", lock=True)
    await session.delete(row)
    await session.commit()
    tell(board.team_id, board.id)


@router.post("/cards/{card_id}/comments", status_code=201)
async def create_comment(
    card_id: UUID, body: Text, user: CurrentUser, session: Session, tell: Teller
) -> Said:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    row = CardComment(card_id=card_id, user_id=user.id, text=body.text)
    session.add(row)
    await record(session, card, user.id, "comment_added")
    await session.commit()
    tell(board.team_id, board.id)
    return Said(
        id=row.id, user_id=user.id, name=user.name, text=row.text, created_at=row.created_at
    )


@router.post("/comments/{comment_id}", status_code=204)
async def change_comment(
    comment_id: UUID, body: Text, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, _ = await find(session, CardComment, comment_id, user.id, "member", lock=True)
    if row.user_id != user.id:
        raise HTTPException(403, NOT_ALLOWED)
    row.text = body.text
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/comments/{comment_id}", status_code=204)
async def delete_comment(
    comment_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    row, board, role = await find(session, CardComment, comment_id, user.id, "member", lock=True)
    if row.user_id != user.id and role != "owner":
        raise HTTPException(403, NOT_ALLOWED)
    await session.delete(row)
    await session.commit()
    tell(board.team_id, board.id)


@router.delete("/links/{link_id}", status_code=204)
async def delete_link(link_id: UUID, user: CurrentUser, session: Session, tell: Teller) -> None:
    row, board, _ = await find(session, CardLink, link_id, user.id, "member", lock=True)
    await session.delete(row)
    await session.commit()
    tell(board.team_id, board.id)


@files_router.post("/cards/{card_id}/files", status_code=204)
async def attach_file(
    card_id: UUID, body: Attach, user: CurrentUser, session: Session, tell: Teller
) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    try:
        # Locks the file, so it cannot be deleted while it is being linked.
        file = await own_file(session, user, body.file_id, "ready")
    except HTTPException:
        raise HTTPException(422, NOT_FOUND) from None
    linked = select(CardFile.file_id).join(File, File.id == CardFile.file_id)
    held = set(await session.scalars(linked.where(CardFile.card_id == card_id, ATTACHED)))
    if file.id not in held:
        if len(held) >= FILES_PER_CARD:
            raise HTTPException(409, f"A card holds {FILES_PER_CARD} files.")
        await session.execute(insert(CardFile).values(card_id=card_id, file_id=file.id))
        await record(session, card, user.id, "file_added", name=file.name)
    await session.commit()
    tell(board.team_id, board.id)


@files_router.get("/cards/{card_id}/files/{file_id}/download")
async def download_file(
    card_id: UUID, file_id: UUID, request: Request, user: CurrentUser, session: Session
) -> Download:
    await find(session, Card, card_id, user.id, "viewer")
    file = await session.scalar(
        select(File)
        .join(CardFile, CardFile.file_id == File.id)
        .where(CardFile.card_id == card_id, File.id == file_id, ATTACHED)
    )
    if file is None:
        raise HTTPException(404, NOT_FOUND)
    storage = storage_of(request)
    url = await ask(storage.download_address(file.key, file.name, DOWNLOAD_LIFETIME))
    return Download(url=url)


@files_router.delete("/cards/{card_id}/files/{file_id}", status_code=204)
async def detach_file(
    card_id: UUID, file_id: UUID, user: CurrentUser, session: Session, tell: Teller
) -> None:
    card, board, _ = await find(session, Card, card_id, user.id, "member", lock=True)
    name = await session.scalar(
        select(File.name)
        .join(CardFile, CardFile.file_id == File.id)
        .where(CardFile.card_id == card_id, File.id == file_id)
    )
    if name is None:
        raise HTTPException(404, NOT_FOUND)
    await session.execute(
        delete(CardFile).where(CardFile.card_id == card_id, CardFile.file_id == file_id)
    )
    await record(session, card, user.id, "file_removed", name=name)
    await session.commit()
    tell(board.team_id, board.id)

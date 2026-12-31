"""Comments on a row. The same rules as comments on a card: members write, each person changes or
deletes their own, and an owner may delete any."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.cards import Said
from app.db import Session
from app.inputs import Comment
from app.live_changes import BookTeller
from app.models import RowComment, TableRow, User
from app.teams import NOT_ALLOWED

router = APIRouter(prefix="/api")

COMMENTS_PER_ROW = 1000
FULL = "A row holds 1000 comments."


class Text(BaseModel):
    text: Comment


@router.get("/rows/{row_id}/comments")
async def list_comments(row_id: UUID, user: CurrentUser, session: Session) -> list[Said]:
    await find(session, TableRow, row_id, user.id, "viewer")
    found = await session.execute(
        select(RowComment, User.name)
        .outerjoin(User, User.id == RowComment.user_id)
        .where(RowComment.row_id == row_id)
        .order_by(RowComment.created_at, RowComment.id)
    )
    return [
        Said(id=c.id, user_id=c.user_id, name=name, text=c.text, created_at=c.created_at)
        for c, name in found
    ]


@router.post("/rows/{row_id}/comments", status_code=201)
async def add_comment(
    row_id: UUID, body: Text, user: CurrentUser, session: Session, tell: BookTeller
) -> Said:
    row, book, _ = await find(session, TableRow, row_id, user.id, "member", lock=True)
    held = await session.scalar(select(func.count()).where(RowComment.row_id == row.id))
    if (held or 0) >= COMMENTS_PER_ROW:
        raise HTTPException(409, FULL)
    comment = RowComment(row_id=row.id, user_id=user.id, text=body.text)
    session.add(comment)
    await session.commit()
    tell(book.team_id, book.id)
    return Said(
        id=comment.id,
        user_id=user.id,
        name=user.name,
        text=comment.text,
        created_at=comment.created_at,
    )


@router.post("/row-comments/{comment_id}", status_code=204)
async def change_comment(
    comment_id: UUID, body: Text, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    comment, book, _ = await find(session, RowComment, comment_id, user.id, "member", lock=True)
    if comment.user_id != user.id:
        raise HTTPException(403, NOT_ALLOWED)
    comment.text = body.text
    await session.commit()
    tell(book.team_id, book.id)


@router.delete("/row-comments/{comment_id}", status_code=204)
async def delete_comment(
    comment_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    comment, book, role = await find(session, RowComment, comment_id, user.id, "member", lock=True)
    if comment.user_id != user.id and role != "owner":
        raise HTTPException(403, NOT_ALLOWED)
    await session.delete(comment)
    await session.commit()
    tell(book.team_id, book.id)

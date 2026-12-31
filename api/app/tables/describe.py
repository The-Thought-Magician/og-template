"""Describe it, get an app: a sentence becomes a book, written piece by piece while the person
watches. The model answers a plan; the plan is tried once without keeping anything, and if a part
fails the model is sent the reasons once. What still fails is left out and said in the last event.

The rows the plan makes are samples: they are marked, and "Remove the samples" removes only those.
"""

import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.ai import ai_for, as_content
from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.db import Session
from app.inputs import Colour
from app.live_changes import BookTeller
from app.models import Book, BookTable, TableRow
from app.tables.book_build import Plan, build, left_out_of
from app.tables.books import BOOKS_PER_TEAM, books_held
from app.teams import find_team

router = APIRouter(prefix="/api")

DESCRIBE_TEXT = 2000
DESCRIBE = (
    "Make a book for what the person describes: a title, its tables (at most 8), each with its "
    "columns (at most 20), its views (at most 8) and 3 to 5 sample rows, and its forms "
    "(at most 4). "
    "The first column of a table is its name, and it is text, a number or a date. "
    "Column kinds: text, long_text, number, checkbox, date, choice, choices, person, url, email, "
    "phone, rating, link, formula, lookup, rollup. "
    "View kinds: grid, board, calendar, gallery, chart. "
    "A choice or choices column gives its choices by name and colour. "
    "A link gives the title of the table it leads to. "
    "A formula is written with column titles in braces. "
    "A lookup or rollup gives its link column by title. "
    "A sample row gives each cell by column title: a choice by its name, a link by the names of "
    "the rows, a date as a number of days from today (negative for the past). "
    "Make nothing else."
)


class DescribeIn(BaseModel):
    text: str = Field(min_length=1, max_length=DESCRIBE_TEXT)
    colour: Colour = "blue"


def describe_prompt(text: str) -> str:
    return f"{DESCRIBE}\n\n{as_content('request', text)}"


def retry_prompt(text: str, plan: Plan, left: list[str]) -> str:
    """The same request, with the plan sent back and the parts that failed."""
    return (
        f"{describe_prompt(text)}\n\n"
        f"These parts of the plan could not be made: {'; '.join(left)}. "
        "Answer the whole plan again with those parts fixed.\n"
        f"{as_content('plan', plan.model_dump_json())}"
    )


@router.post("/teams/{team_id}/describe")
async def describe(
    team_id: UUID,
    body: DescribeIn,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> StreamingResponse:
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    await find_team(session, team_id, user_id, "member")
    if await books_held(session, team_id, template=False) >= BOOKS_PER_TEAM:
        raise HTTPException(409, f"A team holds {BOOKS_PER_TEAM} books.")
    ai = await ai_for(request, session, user, team_id)
    plan = await ai.ask_json(Plan, describe_prompt(body.text))
    left = await left_out_of(
        session,
        settings,
        team_id=team_id,
        user_id=user_id,
        book=None,
        title=plan.title,
        colour=body.colour,
        tables=plan.tables,
        forms=plan.forms,
        sample=True,
    )
    if left:
        plan = await ai.ask_json(Plan, retry_prompt(body.text, plan, left))
    # The model may take a while: no transaction is held while it answers.
    await session.rollback()

    async def stream() -> AsyncIterator[str]:
        async with request.app.state.sessions() as writing:
            await find_team(writing, team_id, user_id, "member", lock=True)
            async for piece in build(
                writing,
                settings,
                team_id=team_id,
                user_id=user_id,
                book=None,
                title=plan.title,
                colour=body.colour,
                tables=plan.tables,
                forms=plan.forms,
                record=True,
                sample=True,
            ):
                if piece.event == "title":
                    tell(team_id, UUID(piece.data["id"]))
                elif piece.event == "done":
                    tell(team_id, UUID(piece.data["book"]))
                yield f"event: {piece.event}\ndata: {json.dumps(piece.data)}\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@router.delete("/books/{book_id}/samples", status_code=204)
async def remove_samples(
    book_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    book, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    in_book = select(BookTable.id).where(BookTable.book_id == book.id)
    await session.execute(
        delete(TableRow).where(TableRow.table_id.in_(in_book), TableRow.sample.is_(True))
    )
    await session.commit()
    tell(book.team_id, book.id)

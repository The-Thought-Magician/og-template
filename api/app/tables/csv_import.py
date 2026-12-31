"""Imports a CSV file into a table: a look at it first, then the rows, into a new book, a new table
or an existing table.

The file is read as the Trello import reads its file: the size is checked while the body arrives,
and the reading runs off the event loop. Nothing is stored until the file has been read.
"""

import asyncio
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.auth import CurrentUser
from app.db import Session
from app.imports import body_of
from app.tables.csv_read import Sheet, read_sheet
from app.teams import find_team

router = APIRouter(prefix="/api")


class LookedColumn(BaseModel):
    title: str
    kind: str
    samples: list[str]


class Looked(BaseModel):
    columns: list[LookedColumn]
    rows: int


def looked(sheet: Sheet) -> Looked:
    return Looked(
        columns=[
            LookedColumn(title=column.title, kind=column.kind, samples=column.samples)
            for column in sheet.columns
        ],
        rows=sheet.rows,
    )


@router.post("/teams/{team_id}/import/csv/look")
async def look_csv(team_id: UUID, request: Request, user: CurrentUser, session: Session) -> Looked:
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    await find_team(session, team_id, user_id, "member")
    # The file can take a while to arrive, so no transaction is held meanwhile.
    await session.rollback()
    raw = await body_of(request)
    sheet = await asyncio.to_thread(read_sheet, raw)
    return looked(sheet)

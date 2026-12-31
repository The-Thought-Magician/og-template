"""Describe an automation in a sentence: the AI drafts it, and the draft is checked like any body.

The model may name only the ids listed for the book or board. A draft it cannot make is refused
with the sentence the check gives, and saved as nothing.
"""

from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import ai_for, as_content
from app.automations.saved import Made, make
from app.automations.shapes import NewAutomation
from app.config import Settings
from app.models import Board, BoardList, BookTable, TableForm, TeamMember, User
from app.tables.shape import columns_of
from app.teams import Role

PROMPT = (
    "Turn the request into one automation for this book or board. "
    "Use only the ids listed below, and only the kinds of trigger and step the shapes allow. "
    "The app turns the automation on in test mode; do not ask for it to be turned on."
)


async def listing(session: AsyncSession, team_id: UUID, book_id: UUID | None) -> str:
    """The ids the model may use: the book's tables, columns and forms, the team's lists and
    people."""
    lines: list[str] = []
    if book_id is not None:
        tables = await session.scalars(
            select(BookTable).where(BookTable.book_id == book_id).order_by(BookTable.position)
        )
        for table in tables:
            lines.append(f"Table {table.id}: {table.title}")
            for column in await columns_of(session, table.id):
                lines.append(f"  Column {column.id}: {column.title} ({column.kind})")
            forms = await session.scalars(select(TableForm).where(TableForm.table_id == table.id))
            for form in forms:
                lines.append(f"  Form {form.id}: {form.title}")
    lists = await session.execute(
        select(BoardList.id, BoardList.title)
        .join(Board, Board.id == BoardList.board_id)
        .where(Board.team_id == team_id, BoardList.archived_at.is_(None))
    )
    for list_id, title in lists.all():
        lines.append(f"List {list_id}: {title}")
    for member in await session.scalars(
        select(TeamMember.user_id).where(TeamMember.team_id == team_id)
    ):
        lines.append(f"Person {member}")
    return "\n".join(lines)


async def describe(
    request: Request,
    session: AsyncSession,
    settings: Settings,
    user: User,
    team_id: UUID,
    role: Role,
    book_id: UUID | None,
    board_id: UUID | None,
    words: str,
) -> Made:
    ai = await ai_for(request, session, user, team_id)
    prompt = f"{await listing(session, team_id, book_id)}\n\n{as_content('request', words)}"
    draft = await ai.ask_json(NewAutomation, f"{PROMPT}\n\n{prompt}")
    return await make(session, settings, user.id, role, team_id, book_id, board_id, draft)

"""Tasks of a CRM: a day, a text, the person row or deal they are about, and the team member who
does them. A task with no person is everybody's. "Today" lists the late ones, today's and the next
seven days, for the person or for everybody."""

from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import AfterValidator, BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, readable
from app.boards.access import find
from app.crm.scope import NO_NAME, NO_PERSON, crm_row, names_of, people_names
from app.db import Session
from app.inputs import TITLE_LENGTH
from app.live_changes import BookTeller
from app.models import CrmBook, CrmTask, TableRow, TeamMember

router = APIRouter(prefix="/api")

NOT_IN_TEAM = "Pick someone in the team."
NEXT_DAYS = 7

TaskText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_LENGTH),
    AfterValidator(readable),
]


class Named(BaseModel):
    id: UUID
    name: str


class NewTask(BaseModel):
    text: TaskText
    day: date
    row: UUID | None = None
    person: UUID | None = None


class TaskChange(BaseModel):
    text: TaskText | None = None
    day: date | None = None
    done: bool | None = None
    row: UUID | None = None
    person: UUID | None = None


class TaskOut(BaseModel):
    id: UUID
    text: str
    day: date
    done: bool
    row: Named | None
    person: Named | None


class Today(BaseModel):
    late: list[TaskOut]
    today: list[TaskOut]
    next: list[TaskOut]


async def shown_tasks(session: AsyncSession, tasks: list[CrmTask]) -> list[TaskOut]:
    row_ids = [task.row_id for task in tasks if task.row_id is not None]
    rows = list(await session.scalars(select(TableRow).where(TableRow.id.in_(row_ids))))
    names = await names_of(session, rows)
    users = await people_names(session, {t.person_id for t in tasks if t.person_id is not None})
    out: list[TaskOut] = []
    for task in tasks:
        row = None
        if task.row_id is not None:
            row = Named(id=task.row_id, name=names.get(task.row_id, NO_NAME))
        person = None
        if task.person_id is not None:
            person = Named(id=task.person_id, name=users.get(task.person_id, NO_PERSON))
        out.append(
            TaskOut(
                id=task.id,
                text=task.text,
                day=task.day,
                done=task.done,
                row=row,
                person=person,
            )
        )
    return out


async def member_of(session: AsyncSession, team_id: UUID, person: UUID) -> None:
    """Refuses with 422 unless the person is in the team."""
    found = await session.scalar(
        select(TeamMember.user_id).where(
            TeamMember.team_id == team_id, TeamMember.user_id == person
        )
    )
    if found is None:
        raise HTTPException(422, NOT_IN_TEAM)


@router.post("/crm/{crm_id}/tasks", status_code=201)
async def add_task(
    crm_id: UUID,
    body: NewTask,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> TaskOut:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "member")
    row_id = None
    if body.row is not None:
        row_id = (await crm_row(session, crm, body.row)).id
    person = user.id if "person" not in body.model_fields_set else body.person
    if person is not None:
        await member_of(session, book.team_id, person)
    task = CrmTask(
        crm_id=crm.id,
        text=body.text,
        day=body.day,
        done=False,
        row_id=row_id,
        person_id=person,
    )
    session.add(task)
    await session.flush()
    shown = (await shown_tasks(session, [task]))[0]
    await session.commit()
    tell(book.team_id, book.id)
    return shown


@router.get("/crm/{crm_id}/tasks")
async def due_tasks(
    crm_id: UUID,
    user: CurrentUser,
    session: Session,
    everyone: bool = False,
) -> Today:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    now = datetime.now(UTC).date()
    query = select(CrmTask).where(
        CrmTask.crm_id == crm.id,
        CrmTask.done.is_(False),
        CrmTask.day <= now + timedelta(days=NEXT_DAYS),
    )
    if not everyone:
        query = query.where(CrmTask.person_id == user.id)
    found = list(await session.scalars(query.order_by(CrmTask.day, CrmTask.id)))
    pairs = list(zip(found, await shown_tasks(session, found), strict=True))
    return Today(
        late=[item for task, item in pairs if task.day < now],
        today=[item for task, item in pairs if task.day == now],
        next=[item for task, item in pairs if task.day > now],
    )


@router.post("/crm-tasks/{task_id}", status_code=204)
async def change_task(
    task_id: UUID,
    body: TaskChange,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> None:
    task, book, _ = await find(session, CrmTask, task_id, user.id, "member", lock=True)
    crm = await session.get(CrmBook, task.crm_id)
    assert crm is not None
    if body.text is not None:
        task.text = body.text
    if body.day is not None:
        task.day = body.day
    if body.done is not None:
        task.done = body.done
    if "row" in body.model_fields_set:
        task.row_id = None if body.row is None else (await crm_row(session, crm, body.row)).id
    if "person" in body.model_fields_set:
        if body.person is not None:
            await member_of(session, book.team_id, body.person)
        task.person_id = body.person
    await session.commit()
    tell(book.team_id, book.id)


@router.delete("/crm-tasks/{task_id}", status_code=204)
async def remove_task(task_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    task, book, _ = await find(session, CrmTask, task_id, user.id, "member", lock=True)
    await session.delete(task)
    await session.commit()
    tell(book.team_id, book.id)

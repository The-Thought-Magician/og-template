"""What a form asks: its fields, their shape on the way in and out, and the rule that keeps a column
a form asks for from being removed or changed to a kind a form cannot take.

A form asks only for the kinds a person can type or tick. A link, a person, a file and a worked-out
column are never on a form, so no public answer can reach them.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import readable
from app.inputs import TITLE_LENGTH, Description, Title
from app.models import TableForm
from app.tables.shape import columns_of

FORM_KINDS = frozenset(
    {
        "text",
        "long_text",
        "url",
        "email",
        "phone",
        "number",
        "checkbox",
        "date",
        "choice",
        "choices",
        "rating",
    }
)
FORMS_PER_TABLE = 20
FIELDS_PER_FORM = 100
DAILY_LIMIT = 200
MAX_DAILY_LIMIT = 100_000
THANKS = "Thank you. Your answer is in."
FULL = "This form takes no more answers today."
FORMS_LIMIT = f"A table holds {FORMS_PER_TABLE} forms."
KIND_NOT_ASKED = (
    "A form asks for text, a number, a checkbox, a date, a choice, a list of choices or a rating."
)
FIELD_TWICE = "Ask for each column once."
UNKNOWN_FIELD = "Pick a column of this table."
IN_USE = 'The form "{title}" uses this column.'

Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_LENGTH),
    AfterValidator(readable),
]


class FieldIn(BaseModel):
    column: UUID
    label: Label
    help: Description = ""
    required: bool = False


class FormIn(BaseModel):
    title: Title
    about: Description = ""
    thanks: Description = THANKS
    open: bool = True
    fields: list[FieldIn] = Field(min_length=1, max_length=FIELDS_PER_FORM)


class FormChange(BaseModel):
    title: Title | None = None
    about: Description | None = None
    thanks: Description | None = None
    open: bool | None = None
    fields: list[FieldIn] | None = Field(default=None, min_length=1, max_length=FIELDS_PER_FORM)


class FormLimit(BaseModel):
    daily_limit: int = Field(ge=0, le=MAX_DAILY_LIMIT)


class FieldOut(BaseModel):
    column: UUID
    label: str
    help: str
    required: bool


class FormOut(BaseModel):
    id: UUID
    title: str
    about: str
    thanks: str
    open: bool
    daily_limit: int
    # Whether a public link to the form is out. The link itself is shown only once, when made.
    shared: bool
    fields: list[FieldOut]


def form_out(form: TableForm) -> FormOut:
    return FormOut(
        id=form.id,
        title=form.title,
        about=form.about,
        thanks=form.thanks,
        open=form.open,
        daily_limit=form.daily_limit,
        shared=form.token_hash is not None,
        fields=[FieldOut.model_validate(field) for field in form.fields],
    )


async def checked_fields(
    session: AsyncSession, table_id: UUID, fields: list[FieldIn]
) -> list[dict[str, Any]]:
    """The fields as they are stored. Each names a column of this table that a form can ask for,
    and each column is named once."""
    named = [field.column for field in fields]
    if len(set(named)) != len(named):
        raise HTTPException(422, FIELD_TWICE)
    kinds = {column.id: column.kind for column in await columns_of(session, table_id)}
    for field in fields:
        if field.column not in kinds:
            raise HTTPException(422, UNKNOWN_FIELD)
        if kinds[field.column] not in FORM_KINDS:
            raise HTTPException(422, KIND_NOT_ASKED)
    return [field.model_dump(mode="json") for field in fields]


async def refuse_on_form(session: AsyncSession, table_id: UUID, column_id: UUID) -> None:
    """Refuses with 409 when a form of the table asks for the column. Call before the column is
    removed or changed to a kind a form cannot take, dry runs too; nothing is written here."""
    forms = await session.scalars(
        select(TableForm)
        .where(TableForm.table_id == table_id)
        .order_by(TableForm.created_at, TableForm.id)
    )
    wanted = str(column_id)
    for form in forms:
        if any(field["column"] == wanted for field in form.fields):
            raise HTTPException(409, IN_USE.format(title=form.title))

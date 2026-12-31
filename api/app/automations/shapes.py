"""What an automation is: its trigger, its conditions and its steps, as they are saved.

A body is checked here for its shape and in checks.py against the book or board it belongs to.
"""

import re
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

MAX_STEPS = 10
MAX_TITLE = 120
TEXT = 2000
BAD_ZONE = "Use a time zone name like Europe/London."
# A {Name} in a value is taken from the row or card, by the title of its column.
PLACEHOLDER = re.compile(r"\{([^{}]{1,200})\}")
TIME = r"^([01]\d|2[0-3]):[0-5]\d$"
TABLE_TRIGGERS = frozenset(
    {"row_made", "row_changed", "row_matches", "date_arrives", "form_answer"}
)
BOARD_TRIGGERS = frozenset({"card_made", "card_moved"})
# Triggers that have a row or a card to act on. A time trigger has none.
WITH_TARGET = TABLE_TRIGGERS | BOARD_TRIGGERS
ROW_STEPS = frozenset({"change", "make_row", "make_card", "give", "notify", "email", "web"})
CARD_STEPS = frozenset({"make_card", "give", "notify", "email", "web"})
# Steps that need a row or card to act on, or a column of one.
NEEDS_TARGET = frozenset({"change", "give"})
OWNER_STEPS = frozenset({"email", "web"})


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(BAD_ZONE) from None
    return name


Zone = Annotated[str, AfterValidator(_zone)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RowMade(Strict):
    kind: Literal["row_made"]
    table_id: UUID


class RowChanged(Strict):
    kind: Literal["row_changed"]
    table_id: UUID
    columns: list[UUID] = Field(min_length=1, max_length=100)


class RowMatches(Strict):
    """A row that comes to match the filter, in the query's shape."""

    kind: Literal["row_matches"]
    table_id: UUID
    filter: dict[str, Any]


class DateArrives(Strict):
    """A row whose date column is today, in the zone. A date column without a time."""

    kind: Literal["date_arrives"]
    table_id: UUID
    column: UUID
    zone: Zone


class FormAnswer(Strict):
    kind: Literal["form_answer"]
    table_id: UUID
    form_id: UUID


class Every(Strict):
    """Every day at a time, or on one weekday (0 is Monday) at a time, in the zone."""

    kind: Literal["every"]
    time: str = Field(pattern=TIME)
    weekday: int | None = Field(default=None, ge=0, le=6)
    zone: Zone


class CardMade(Strict):
    kind: Literal["card_made"]


class CardMoved(Strict):
    kind: Literal["card_moved"]
    list_id: UUID | None = None


Trigger = Annotated[
    RowMade | RowChanged | RowMatches | DateArrives | FormAnswer | Every | CardMade | CardMoved,
    Field(discriminator="kind"),
]


class ChangeCells(Strict):
    """Changes cells of the row that set the automation off. Values may hold {Column}."""

    kind: Literal["change"]
    cells: dict[str, str] = Field(min_length=1, max_length=100)


class MakeRow(Strict):
    kind: Literal["make_row"]
    table_id: UUID
    cells: dict[str, str] = Field(default_factory=dict, max_length=100)


class MakeCard(Strict):
    kind: Literal["make_card"]
    list_id: UUID
    title: str = Field(min_length=1, max_length=TEXT)


class Give(Strict):
    """Gives the row or card to a person: a person column of the row, or the card's people."""

    kind: Literal["give"]
    user_id: UUID
    column: UUID | None = None


class Notify(Strict):
    kind: Literal["notify"]
    user_id: UUID
    text: str = Field(min_length=1, max_length=TEXT)


class Email(Strict):
    """To a person of the team, or to the email address in a column of the row. Not both."""

    kind: Literal["email"]
    column: UUID | None = None
    user_id: UUID | None = None
    subject: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=TEXT)


class Web(Strict):
    """Sends the chosen columns as JSON to an https address, signed with the automation's secret."""

    kind: Literal["web"]
    url: str = Field(min_length=1, max_length=2000)
    columns: list[UUID] = Field(default_factory=list, max_length=100)


Step = Annotated[
    ChangeCells | MakeRow | MakeCard | Give | Notify | Email | Web,
    Field(discriminator="kind"),
]


class NewAutomation(Strict):
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    trigger: Trigger
    conditions: dict[str, Any] | None = None
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)


def placeholders(text: str) -> list[str]:
    """The names in {Name} of a value, without the braces."""
    return [found.strip() for found in PLACEHOLDER.findall(text)]

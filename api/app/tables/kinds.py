"""What each kind of column holds: how a value is checked and stored, and how it reads in SQL.

Only this file knows the kinds. Every write goes through `check`, so a stored value is always
castable, and `read` gives the value as a typed SQL expression, null when the cell is empty.
An empty value is not stored: the cell has no key in `cells`.

Link cells are not in `cells` either. `check` returns what a link write does (`LinkEdit`), and
`store_links` writes it to `row_links`, on both sides at once. A link is held once, by the side
whose column id is the smaller, and the partner column reads the same rows the other way round.
File cells are written by the file routes only.
"""

import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, NamedTuple, get_args
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    ValidationError,
)
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    Numeric,
    Uuid,
    cast,
    delete,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.inputs import TEXT_LENGTH as LONG_TEXT_LENGTH
from app.inputs import Colour, Title, sensible, storable
from app.models import RowFile, RowLink, TableColumn, TableRow, TeamMember

BAD_ZONE = "Use a time zone name like Europe/London."
TEXT_LENGTH = 1000
URL_LENGTH = 2000
EMAIL_LENGTH = 254
PHONE = re.compile(r"\+?[0-9][0-9 ()\-]{5,24}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
CHOICES = 200
LINKS_PER_CELL = 100
LINK_ROWS_SHOWN = 100
NAME_KINDS = frozenset({"text", "number", "date"})
CHOICE_KINDS = frozenset({"choice", "choices"})
TITLE = TypeAdapter(Title)


class Strict(BaseModel):
    """Options refuse fields that the kind does not name."""

    model_config = ConfigDict(extra="forbid")


class Nothing(Strict):
    """A kind with no options."""


class NumberOptions(Strict):
    """`decimals` and `sign` only say how a number is shown. The stored text keeps every digit."""

    decimals: StrictInt = Field(default=0, ge=0, le=6)
    sign: Literal["", "%", "$", "€", "£", "₹"] = ""


class DateOptions(Strict):
    time: StrictBool = False


class NewChoice(Strict):
    # An id is kept when it is one of the column's choices, and a new one is made otherwise.
    id: UUID | None = None
    name: Title
    colour: Colour


class ChoiceOptions(Strict):
    choices: list[NewChoice] = Field(default_factory=list, max_length=CHOICES)


class LinkOptions(Strict):
    table: UUID


class Scope:
    """A check's session and team. The team's members are read once, when a person is first checked.

    A request makes one Scope and passes it to every check, so the members are read once per
    request and not once per cell.
    """

    def __init__(self, session: AsyncSession, team_id: UUID) -> None:
        self.session = session
        self.team_id = team_id
        self._members: frozenset[UUID] | None = None

    async def members(self) -> frozenset[UUID]:
        if self._members is None:
            found = await self.session.scalars(
                select(TeamMember.user_id).where(TeamMember.team_id == self.team_id)
            )
            self._members = frozenset(found)
        return self._members


Checker = Callable[[Scope, dict[str, Any], object], Awaitable[object]]
Reader = Callable[[TableColumn], ColumnElement[Any]]


class Kind(NamedTuple):
    options: type[Strict]
    check: Checker
    read: Reader


def _text(value: object, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Use text.")
    text = storable(value.strip())
    if len(text) > limit:
        raise ValueError(f"Use at most {limit} characters.")
    return text or None


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("Pick from the list.")
    try:
        return UUID(value)
    except ValueError:
        raise ValueError("Pick from the list.") from None


async def _words(_: Scope, __: dict[str, Any], value: object) -> object:
    return _text(value, LONG_TEXT_LENGTH)


async def _line(_: Scope, __: dict[str, Any], value: object) -> object:
    text = _text(value, TEXT_LENGTH)
    if text is not None and "\n" in text:
        raise ValueError("Use one line.")
    return text


async def _url(_: Scope, __: dict[str, Any], value: object) -> object:
    text = _text(value, URL_LENGTH)
    if text is None:
        return None
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Use a web address that starts with http:// or https://.")
    return text


async def _email(_: Scope, __: dict[str, Any], value: object) -> object:
    text = _text(value, EMAIL_LENGTH)
    if text is not None and EMAIL.fullmatch(text) is None:
        raise ValueError("Use an email address like name@example.com.")
    return text


async def _phone(_: Scope, __: dict[str, Any], value: object) -> object:
    text = _text(value, 26)
    if text is not None and PHONE.fullmatch(text) is None:
        raise ValueError("Use a phone number with digits, spaces, brackets or dashes.")
    return text


DIGITS_TOO_MANY = "Use at most 15 digits before the point and 6 after it."


async def _number(_: Scope, __: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    return number_text(value)


def number_text(value: object) -> str:
    """The stored text of a number: at most 15 digits before the point and 6 after it."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError("Use a number, as text like 12.5.")
    # Checked before any text is made, so a huge exponent or integer cannot make a huge string.
    if isinstance(value, int) and abs(value) >= 10**15:
        raise ValueError(DIGITS_TOO_MANY)
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("Use a number, as text like 12.5.") from None
    if not number.is_finite():
        raise ValueError("Use a number, as text like 12.5.")
    if number.is_zero():
        return "0"
    if not -6 <= number.adjusted() <= 14:
        raise ValueError(DIGITS_TOO_MANY)
    whole, point, fraction = format(number, "f").lstrip("-").partition(".")
    if len(whole.lstrip("0")) > 15 or len(fraction.rstrip("0")) > 6:
        raise ValueError(DIGITS_TOO_MANY)
    return format(number.normalize(), "f")


async def _checkbox(_: Scope, __: dict[str, Any], value: object) -> object:
    if value is None or value is False:
        return None
    if value is True:
        return True
    raise ValueError("Tick it or leave it empty.")


def _year_ok(year: int) -> None:
    if not 1970 <= year <= 9000:
        raise ValueError("Use a year from 1970 to 9000.")


async def _date(_: Scope, options: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Use a date like 2026-12-31.")
    if options["time"]:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Use a date and time like 2026-12-31T10:30:00+05:30.") from None
        if moment.tzinfo is None:
            raise ValueError("Use a time zone with the time.")
        return sensible(moment).astimezone(UTC).isoformat()
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a date like 2026-12-31.") from None
    _year_ok(day.year)
    return day.isoformat()


async def _choice(_: Scope, options: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    if not isinstance(value, str) or value not in {c["id"] for c in options["choices"]}:
        raise ValueError("Pick one of the choices.")
    return value


async def _choices(_: Scope, options: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    ids = {c["id"] for c in options["choices"]}
    if not isinstance(value, list) or any(not isinstance(v, str) or v not in ids for v in value):
        raise ValueError("Pick choices from the list.")
    if len(set(value)) != len(value):
        raise ValueError("Pick each choice once.")
    return value or None


async def _person(scope: Scope, _: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    person = _uuid(value)
    if person not in await scope.members():
        raise ValueError("Pick someone in the team.")
    return str(person)


async def _rating(_: Scope, __: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
        raise ValueError("Use a rating from 1 to 5.")
    return value


async def _file(_: Scope, __: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    raise ValueError("Files are added with the file routes.")


@dataclass(frozen=True)
class LinkEdit:
    """What a write does to a link cell: replace all of its rows, or add some and remove some."""

    replace: list[str] | None
    add: list[str] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)


async def _linked_ids(scope: Scope, options: dict[str, Any], value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > LINKS_PER_CELL:
        raise ValueError(f"Pick at most {LINKS_PER_CELL} rows.")
    ids = [_uuid(v) for v in value]
    if len(set(ids)) != len(ids):
        raise ValueError("Pick each row once.")
    found = await scope.session.scalars(
        select(TableRow.id).where(TableRow.table_id == UUID(options["table"]), TableRow.id.in_(ids))
    )
    if len(list(found)) != len(ids):
        raise ValueError("Pick rows from the linked table.")
    return [str(i) for i in ids]


async def _links(scope: Scope, options: dict[str, Any], value: object) -> LinkEdit:
    """A list replaces the cell's rows. `{"add": [...], "remove": [...]}` changes some of them."""
    if value is None:
        return LinkEdit(replace=[])
    if not isinstance(value, dict):
        return LinkEdit(replace=await _linked_ids(scope, options, value))
    add, remove = value.get("add", []), value.get("remove", [])
    if set(value) - {"add", "remove"} or not isinstance(add, list) or not isinstance(remove, list):
        raise ValueError('Give a list of rows, or "add" and "remove" lists.')
    ids = await _linked_ids(scope, options, add + remove)
    return LinkEdit(replace=None, add=ids[: len(add)], remove=ids[len(add) :])


async def _worked_out(_: Scope, __: dict[str, Any], value: object) -> object:
    if value is None:
        return None
    raise ValueError("The table works this out. It cannot be set.")


def _cell(column: TableColumn) -> ColumnElement[Any]:
    return TableRow.cells[str(column.id)]


def stores_links(column: TableColumn) -> bool:
    """Whether this side of a link holds the rows. The side with the smaller column id does."""
    return column.id < UUID(column.options["partner"])


def link_columns(
    column: TableColumn,
) -> tuple[UUID, InstrumentedAttribute[UUID], InstrumentedAttribute[UUID]]:
    """The column id that holds a link in `row_links`, then this side's row and the other row."""
    if stores_links(column):
        return column.id, RowLink.row_id, RowLink.target_id
    return UUID(column.options["partner"]), RowLink.target_id, RowLink.row_id


def _links_read(column: TableColumn) -> ColumnElement[Any]:
    partner = UUID(column.options["partner"])
    if stores_links(column):
        return (
            select(func.array_agg(aggregate_order_by(RowLink.target_id, RowLink.position)))
            .where(RowLink.column_id == column.id, RowLink.row_id == TableRow.id)
            .scalar_subquery()
        )
    return (
        select(func.array_agg(aggregate_order_by(RowLink.row_id, RowLink.position)))
        .where(RowLink.column_id == partner, RowLink.target_id == TableRow.id)
        .scalar_subquery()
    )


def _files_read(column: TableColumn) -> ColumnElement[Any]:
    return (
        select(func.array_agg(RowFile.file_id))
        .where(RowFile.column_id == column.id, RowFile.row_id == TableRow.id)
        .scalar_subquery()
    )


def _text_read(column: TableColumn) -> ColumnElement[Any]:
    return _cell(column).astext


def _date_read(column: TableColumn) -> ColumnElement[Any]:
    if column.options.get("time"):
        return cast(_cell(column).astext, DateTime(timezone=True))
    return cast(_cell(column).astext, Date)


def _choices_read(column: TableColumn) -> ColumnElement[Any]:
    return _cell(column)


KINDS: dict[str, Kind] = {
    "text": Kind(Nothing, _line, _text_read),
    "long_text": Kind(Nothing, _words, _text_read),
    "number": Kind(
        NumberOptions,
        _number,
        lambda column: cast(_cell(column).astext, Numeric(21, 6)),
    ),
    "checkbox": Kind(Nothing, _checkbox, lambda column: cast(_cell(column).astext, Boolean)),
    "date": Kind(DateOptions, _date, _date_read),
    "choice": Kind(ChoiceOptions, _choice, _text_read),
    "choices": Kind(ChoiceOptions, _choices, _choices_read),
    "person": Kind(Nothing, _person, lambda column: cast(_cell(column).astext, Uuid)),
    "url": Kind(Nothing, _url, _text_read),
    "email": Kind(Nothing, _email, _text_read),
    "phone": Kind(Nothing, _phone, _text_read),
    "rating": Kind(Nothing, _rating, lambda column: cast(_cell(column).astext, Integer)),
    "file": Kind(Nothing, _file, _files_read),
    "link": Kind(LinkOptions, _links, _links_read),
    "created_at": Kind(Nothing, _worked_out, lambda _: TableRow.created_at.expression),
    "updated_at": Kind(Nothing, _worked_out, lambda _: TableRow.updated_at.expression),
    "created_by": Kind(Nothing, _worked_out, lambda _: TableRow.created_by.expression),
}


def settle(kind: str, raw: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    """The options to store for a kind. Choices keep the ids they had, and get new ones otherwise.

    Raises ValueError with a sentence when the options do not fit the kind.
    """
    try:
        model = KINDS[kind].options.model_validate(raw)
    except ValidationError as error:
        raise ValueError(error.errors()[0]["msg"]) from None
    if isinstance(model, ChoiceOptions):
        given = [str(choice.id) for choice in model.choices if choice.id is not None]
        if len(set(given)) != len(given):
            raise ValueError("Give each choice once.")
        names = [choice.name.casefold() for choice in model.choices]
        if len(set(names)) != len(names):
            raise ValueError("Two choices cannot have the same name.")
        known = {choice["id"] for choice in (current or {}).get("choices", [])}
        choices: list[dict[str, str]] = []
        for choice in model.choices:
            kept = str(choice.id) if choice.id is not None and str(choice.id) in known else None
            choices.append(
                {
                    "id": kept or str(uuid4()),
                    "name": choice.name,
                    "colour": choice.colour,
                }
            )
        return {"choices": choices}
    if isinstance(model, LinkOptions):
        return {"table": str(model.table)}
    return model.model_dump(mode="json")


async def check(scope: Scope, column: TableColumn, value: object) -> object:
    """What to store for a value: None for an empty one, and for a link, its list of row ids.

    Raises ValueError with a sentence when the value is refused.
    """
    return await KINDS[column.kind].check(scope, column.options, value)


async def store_links(
    session: AsyncSession, column: TableColumn, row_id: UUID, edit: LinkEdit
) -> None:
    """Writes a link change from this row's side. The other side reads the same rows."""
    key, mine, other = link_columns(column)
    stores = stores_links(column)

    def link(row: UUID, target: UUID, position: int) -> RowLink:
        if stores:
            return RowLink(column_id=key, row_id=row, target_id=target, position=position)
        return RowLink(column_id=key, row_id=target, target_id=row, position=position)

    if edit.replace is not None:
        held = await session.scalar(
            select(func.count()).where(RowLink.column_id == key, mine == row_id)
        )
        if (held or 0) > LINKS_PER_CELL:
            raise HTTPException(
                409,
                f"This cell holds more than {LINKS_PER_CELL} rows. "
                "Add and remove rows instead of replacing them.",
            )
        await session.execute(delete(RowLink).where(RowLink.column_id == key, mine == row_id))
        session.add_all(link(row_id, UUID(i), n) for n, i in enumerate(edit.replace))
        return
    if edit.remove:
        await session.execute(
            delete(RowLink).where(
                RowLink.column_id == key, mine == row_id, other.in_([UUID(i) for i in edit.remove])
            )
        )
    if edit.add:
        held = set(
            await session.scalars(
                select(other).where(
                    RowLink.column_id == key, mine == row_id, other.in_([UUID(i) for i in edit.add])
                )
            )
        )
        last = await session.scalar(
            select(func.max(RowLink.position)).where(RowLink.column_id == key, mine == row_id)
        )
        new = [UUID(i) for i in edit.add if UUID(i) not in held]
        start = 0 if last is None else last + 1
        session.add_all(link(row_id, target, start + n) for n, target in enumerate(new))


def _choice_id(column: TableColumn, name: str) -> str | None:
    for choice in column.options["choices"]:
        if choice["name"].casefold() == name.strip().casefold():
            return str(choice["id"])
    return None


def as_text(column: TableColumn, value: object) -> str | None:
    """The text a stored value shows as, for another kind to check. None when it shows none."""
    if column.kind == "choice" and isinstance(value, str):
        names = [c["name"] for c in column.options["choices"] if c["id"] == value]
        return names[0] if names else None
    if column.kind == "choices" and isinstance(value, list):
        names = [c["name"] for c in column.options["choices"] if c["id"] in value]
        return ", ".join(names) if names else None
    if column.kind == "checkbox" and value is True:
        return "true"
    if column.kind in {"text", "long_text", "url", "email", "phone", "number", "date", "rating"}:
        return str(value) if isinstance(value, str | int) else None
    return None


def keep(column: TableColumn, value: object) -> object:
    """The value without the choices that the column no longer has. None when none is left."""
    known = {c["id"] for c in column.options.get("choices", [])}
    if column.kind == "choice":
        return value if value in known else None
    if column.kind == "choices" and isinstance(value, list):
        return [i for i in value if i in known] or None
    return value


async def convert(
    scope: Scope,
    old: TableColumn,
    new: TableColumn,
    value: object,
    zone: ZoneInfo,
) -> tuple[object, bool]:
    """What a stored value becomes in the new column, and whether something was lost on the way.

    Within one kind only choices that the new options dropped are lost. A date changes its form
    when its time is switched on or off, in the zone given. Across kinds, the value goes as text
    into the new kind's check, and a choice is matched by its name.
    """
    if old.kind == new.kind:
        if old.kind == "date" and old.options.get("time") != new.options.get("time"):
            return await date_in_form(scope, new, value, zone)
        kept = keep(new, value)
        return kept, kept != value
    text = as_text(old, value)
    if text is None:
        return None, True
    target: object = text
    if new.kind == "choice":
        found = _choice_id(new, text)
        if found is None:
            return None, True
        target = found
    elif new.kind == "choices":
        whole = _choice_id(new, text)
        ids = [whole] if whole is not None else [_choice_id(new, part) for part in text.split(",")]
        if None in ids:
            return None, True
        target = ids
    try:
        return await check(scope, new, target), False
    except ValueError:
        return None, True


async def date_in_form(
    scope: Scope, new: TableColumn, value: object, zone: ZoneInfo
) -> tuple[object, bool]:
    """A date with a time becomes its day in the zone; a day becomes midnight in the zone."""
    assert isinstance(value, str)
    if new.options.get("time"):
        target = datetime.combine(date.fromisoformat(value), time(), tzinfo=zone).isoformat()
    else:
        target = datetime.fromisoformat(value).astimezone(zone).date().isoformat()
    try:
        return await check(scope, new, target), False
    except ValueError:
        return None, True


def zone_of(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, BAD_ZONE) from None


def _is_title(text: str) -> bool:
    try:
        TITLE.validate_python(text)
    except ValidationError:
        return False
    return True


def choices_from(column: TableColumn, values: list[object]) -> dict[str, Any]:
    """Choices made from the texts a column holds, for a kind that has no choices of its own.

    The most used texts come first, ties by text. Each name is kept once whatever the case, a text
    that is not a valid title is left out, and at most CHOICES are made. Colours come in turn.
    """
    counts = Counter(text for value in values if (text := as_text(column, value)) is not None)
    names: list[str] = []
    seen: set[str] = set()
    for text, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if text.casefold() in seen or not _is_title(text):
            continue
        seen.add(text.casefold())
        names.append(text)
        if len(names) == CHOICES:
            break
    colours = get_args(Colour)
    return {
        "choices": [
            {"id": str(uuid4()), "name": name, "colour": colours[number % len(colours)]}
            for number, name in enumerate(names)
        ]
    }

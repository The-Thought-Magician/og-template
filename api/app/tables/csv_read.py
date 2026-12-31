"""Reads a CSV file: its text, its separator, its titles, and the kind each column is guessed to be.

Nothing here touches the database or the request, so the whole reading runs off the event loop.
A guess looks at every value of a column, never at a sample. A value that a guess would not take
is still checked by the kind itself when the rows are written, so a wrong guess leaves cells out
and never stores a wrong value.
"""

import codecs
import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from fastapi import HTTPException
from pydantic import ValidationError

from app.imports import line, web_link
from app.inputs import TITLE_LENGTH, Colour
from app.tables.kinds import EMAIL, EMAIL_LENGTH, TEXT_LENGTH, TITLE, number_text, settle

MAX_COLUMNS = 100
GUESS_CHOICES = 20
CHOICE_NAME = 60
SAMPLES = 3
SAMPLE_LENGTH = 100
SEPARATORS = (",", ";", "\t")
HEAD_BYTES = 1000
WORDS = {"yes": True, "no": False, "true": True, "false": False}
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NAME_KINDS = frozenset({"text", "number", "date"})
EMPTY_FILE = "The file is empty."
NO_TITLES = "The first line holds the titles, and it is empty."
NOT_TEXT = "The file is not text we can read."
NOT_CSV = "The file is not a CSV file we can read."


@dataclass(frozen=True)
class Column:
    """A column of the file: its title, the kind it is guessed to be, its options, and its
    values, one for each row ('' when empty)."""

    title: str
    kind: str
    options: dict[str, Any]
    values: list[str]

    @property
    def samples(self) -> list[str]:
        return [value[:SAMPLE_LENGTH] for value in self.values if value][:SAMPLES]


@dataclass(frozen=True)
class Sheet:
    columns: list[Column]
    rows: int


def decode(raw: bytes) -> str:
    """The text of the file: UTF-8 with or without its mark, UTF-16 with its mark or without
    (little endian unless the odd bytes are the empty ones), else Windows-1252."""
    if not raw:
        raise HTTPException(422, EMPTY_FILE)
    try:
        if raw.startswith(codecs.BOM_UTF8):
            return raw.decode("utf-8-sig")
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return raw.decode("utf-16")
        head = raw[:HEAD_BYTES]
        if head.count(b"\x00"):
            wide = (
                "utf-16-le"
                if head[1::2].count(b"\x00") > head[0::2].count(b"\x00")
                else "utf-16-be"
            )
            return raw.decode(wide)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp1252")
    except UnicodeDecodeError:
        raise HTTPException(422, NOT_TEXT) from None


def separator_of(text: str) -> str:
    """The separator that gives the first line the most fields. A comma when none does."""
    first = text.split("\n", 1)[0]
    best, most = ",", 0
    for candidate in SEPARATORS:
        count = len(next(csv.reader([first], delimiter=candidate)))
        if count > most:
            best, most = candidate, count
    return best


def rows_of(text: str, separator: str) -> list[list[str]]:
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=separator))
    except csv.Error:
        raise HTTPException(422, NOT_CSV) from None


def titles_of(header: list[str]) -> list[str]:
    """The titles: an empty one becomes "Column N" (N its place), and a repeat gets " 2", " 3" and
    so on. Titles are unique whatever their case, as the table's columns are."""
    taken: set[str] = set()
    titles: list[str] = []
    for number, raw in enumerate(header, 1):
        base = line(raw, TITLE_LENGTH, Counter[str]()) or f"Column {number}"
        title, count = base, 1
        while title.casefold() in taken:
            count += 1
            suffix = f" {count}"
            title = base[: TITLE_LENGTH - len(suffix)] + suffix
        taken.add(title.casefold())
        titles.append(title)
    return titles


def day_ok(value: str) -> bool:
    if DAY.fullmatch(value) is None:
        return False
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return False
    return 1970 <= day.year <= 9000


def moment_ok(value: str) -> bool:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return False
    return moment.tzinfo is not None and 1970 <= moment.year <= 9000


def dated(values: list[str]) -> dict[str, bool] | None:
    """`{"time": ...}` when every value is a day, or every value is a moment with its zone."""
    if all(day_ok(value) for value in values):
        return {"time": False}
    if all(moment_ok(value) for value in values):
        return {"time": True}
    return None


def number_ok(value: str) -> bool:
    try:
        number_text(value)
    except ValueError:
        return False
    return True


def name_ok(value: str) -> bool:
    if len(value) > CHOICE_NAME:
        return False
    try:
        TITLE.validate_python(value)
    except ValidationError:
        return False
    return True


def choice_names(values: list[str]) -> list[str] | None:
    """The different values of a choice column, each name once whatever its case, in the order
    they first come. None when the values are not a choice: too many, or each used less than
    twice on average, or a value that is not a name."""
    names: dict[str, str] = {}
    for value in values:
        names.setdefault(value.casefold(), value)
    if len(names) > GUESS_CHOICES or len(values) < 2 * len(names):
        return None
    if not all(name_ok(name) for name in names.values()):
        return None
    return list(names.values())


def kind_of(values: list[str]) -> str:
    """The kind of a column from its values, which are never empty here: checkbox, number, date,
    url, email, choice, long text, else text."""
    if not values:
        return "text"
    if all(value.casefold() in WORDS for value in values):
        return "checkbox"
    if all(number_ok(value) for value in values):
        return "number"
    if dated(values) is not None:
        return "date"
    if all(web_link(value) is not None for value in values):
        return "url"
    if all(len(value) <= EMAIL_LENGTH and EMAIL.fullmatch(value) for value in values):
        return "email"
    if choice_names(values) is not None:
        return "choice"
    if any("\n" in value or "\r" in value or len(value) > TEXT_LENGTH for value in values):
        return "long_text"
    return "text"


def places(value: str) -> int:
    """The places after the point that a number has, as it is written."""
    return max(0, -int(Decimal(value).normalize().as_tuple().exponent))


def options_of(kind: str, values: list[str]) -> dict[str, Any]:
    """The options a guessed column is made with. A choice has its names, in colours in turn."""
    if kind == "number":
        return settle("number", {"decimals": min(6, max((places(v) for v in values), default=0))})
    if kind == "date":
        return settle("date", dated(values) or {"time": False})
    if kind == "choice":
        colours = get_args(Colour)
        names = choice_names(values) or []
        choices = [
            {"name": name, "colour": colours[number % len(colours)]}
            for number, name in enumerate(names)
        ]
        return settle("choice", {"choices": choices})
    return {}


def pad(row: list[str], width: int) -> list[str]:
    """A row as exactly `width` cells, each stripped: a short row is filled with empty cells, and
    a cell past the last column is left out."""
    return [row[index].strip() if index < len(row) else "" for index in range(width)]


def read_sheet(raw: bytes) -> Sheet:
    """The columns and rows of a file. A blank row (every cell empty) is not a row."""
    text = decode(raw)
    grid = rows_of(text, separator_of(text))
    header = next(iter(grid), [])
    if not header:
        raise HTTPException(422, NO_TITLES)
    width = len(header)
    if width > MAX_COLUMNS:
        raise HTTPException(422, f"A table holds {MAX_COLUMNS} columns. This file has {width}.")
    body = [pad(row, width) for row in grid[1:] if any(cell.strip() for cell in row)]
    columns: list[Column] = []
    for index, title in enumerate(titles_of(header)):
        values = [row[index] for row in body]
        kind = kind_of([value for value in values if value])
        if index == 0 and kind not in NAME_KINDS:
            kind = "text"
        options = options_of(kind, [value for value in values if value])
        columns.append(Column(title=title, kind=kind, options=options, values=values))
    return Sheet(columns=columns, rows=len(body))

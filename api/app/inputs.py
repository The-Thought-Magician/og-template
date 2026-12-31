"""What a person may type on a board."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, StringConstraints

from app.auth import readable

TITLE_LENGTH = 200
TEXT_LENGTH = 20_000


def storable(text: str) -> str:
    """Line breaks and tabs are fine here. The database refuses these two."""
    if any(c == "\x00" or unicodedata.category(c) == "Cs" for c in text):
        raise ValueError("Use ordinary characters.")
    return text


def sensible(due: datetime) -> datetime:
    """A year near either end can fall outside what a date holds once it is turned into UTC."""
    if not 1970 <= due.year <= 9000:
        raise ValueError("Use a year from 1970 to 9000.")
    return due


Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=TITLE_LENGTH),
    AfterValidator(readable),
]
Description = Annotated[str, StringConstraints(max_length=TEXT_LENGTH), AfterValidator(storable)]
Comment = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TEXT_LENGTH),
    AfterValidator(storable),
]
Due = Annotated[AwareDatetime, AfterValidator(sensible)]
Colour = Literal["blue", "green", "yellow", "orange", "red", "purple", "pink", "grey"]

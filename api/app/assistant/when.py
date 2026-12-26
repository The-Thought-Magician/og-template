"""Times as the owner means them: without an offset they are in the owner's time zone."""

from calendar import monthrange
from datetime import datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator

from app.config import Settings

Repeat = Literal["once", "daily", "weekly", "monthly"]


def _bounded(value: datetime) -> datetime:
    if not 2000 <= value.year <= 2200:
        raise ValueError("the year must be between 2000 and 2200")
    return value


When = Annotated[datetime, AfterValidator(_bounded)]


def aware(value: datetime, settings: Settings) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=ZoneInfo(settings.assistant_timezone))


def local(value: datetime, settings: Settings) -> str:
    zone = ZoneInfo(settings.assistant_timezone)
    return f"{value.astimezone(zone):%a %d %b %Y %H:%M} ({settings.assistant_timezone})"


def _occurrence(start: datetime, repeat: str, number: int) -> datetime:
    if repeat == "monthly":
        years, month = divmod(start.month - 1 + number, 12)
        year, month = start.year + years, month + 1
        return start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))
    # Adding days to a zoned time keeps the clock time across daylight saving changes.
    return start + timedelta(days=number * (7 if repeat == "weekly" else 1))


def next_after(
    start: datetime, repeat: str, after: datetime, settings: Settings
) -> datetime | None:
    """The first time of a repeating reminder later than `after`, counted from its first."""
    if repeat == "once":
        return None
    first = start.astimezone(ZoneInfo(settings.assistant_timezone))
    number = 1
    while (found := _occurrence(first, repeat, number)) <= after:
        number += 1
    return found

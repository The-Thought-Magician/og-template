"""Schedule expressions: at, rate and cron, in a time zone.

https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html
"""

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.cloud.errors import validation

AT = re.compile(r"at\((\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\)")
RATE = re.compile(r"rate\((\d{1,7}) (minute|hour|day)s?\)")
CRON = re.compile(r"cron\(([^()]+)\)")
UNITS = {"minute": timedelta(minutes=1), "hour": timedelta(hours=1), "day": timedelta(days=1)}
LONGEST_RATE = timedelta(days=36500)
MONTHS = [name.upper() for name in calendar.month_abbr[1:]]
# 1 is Sunday.
DAYS = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]


class Expression(Protocol):
    def next_after(self, moment: datetime, anchor: datetime) -> datetime | None:
        """The first time after `moment`. Rates count from `anchor`."""
        ...


def zone_of(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise validation(f"Unknown time zone {name!r}.") from None


def instant(local: datetime, zone: ZoneInfo) -> datetime | None:
    """The UTC time of a wall clock time, or None when the clocks jump over it.

    A time that happens twice is the second one, as Amazon's page says.
    """
    found = local.replace(tzinfo=zone, fold=1).astimezone(UTC)
    return found if found.astimezone(zone).replace(tzinfo=None) == local else None


@dataclass(frozen=True)
class At:
    when: datetime

    def next_after(self, moment: datetime, anchor: datetime) -> datetime | None:
        return self.when if self.when > moment else None


@dataclass(frozen=True)
class Rate:
    """A day is 24 hours, whatever the clocks do."""

    period: timedelta

    def next_after(self, moment: datetime, anchor: datetime) -> datetime | None:
        if moment < anchor:
            return anchor
        return anchor + ((moment - anchor) // self.period + 1) * self.period


@dataclass(frozen=True)
class Cron:
    minutes: list[int]
    hours: list[int]
    day_matches: Callable[[date], bool]
    months: set[int]
    years: set[int]
    zone: ZoneInfo

    def next_after(self, moment: datetime, anchor: datetime) -> datetime | None:
        start = moment.astimezone(self.zone)
        day = start.date()
        while day.year <= 2199:
            if day.year not in self.years:
                day = date(day.year + 1, 1, 1)
                continue
            if day.month not in self.months:
                day = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
                continue
            if self.day_matches(day):
                first = start.hour if day == start.date() else 0
                for hour in (hour for hour in self.hours if hour >= first):
                    for minute in self.minutes:
                        local = datetime(day.year, day.month, day.day, hour, minute)
                        found = instant(local, self.zone)
                        if found and found > moment:
                            return found
            day += timedelta(days=1)
        return None


def _bad(part: str) -> Exception:
    return validation(f"Invalid Schedule Expression: {part!r}.")


def _number(text: str, low: int, high: int, names: list[str]) -> int:
    if text.upper() in names:
        return names.index(text.upper()) + 1
    if not text.isascii() or not text.isdigit() or not low <= int(text) <= high:
        raise _bad(text)
    return int(text)


def _values(field: str, low: int, high: int, names: list[str] | None = None) -> set[int]:
    """One field of numbers: lists, ranges, * and /."""
    found: set[int] = set()
    for part in field.split(","):
        body, slash, step_text = part.partition("/")
        step = _number(step_text, 1, high, []) if slash else 1
        if body == "*":
            first, last = low, high
        else:
            start, dash, end = body.partition("-")
            first = _number(start, low, high, names or [])
            last = _number(end, low, high, names or []) if dash else (high if slash else first)
        if last < first:
            raise _bad(part)
        found.update(range(first, last + 1, step))
    return found


def _weekday(day: date) -> int:
    return day.isoweekday() % 7 + 1


def _month_end(day: date) -> int:
    return calendar.monthrange(day.year, day.month)[1]


def _nearest_weekday(day: date, wanted: int) -> int:
    """The weekday closest to day `wanted` of `day`'s month, without leaving the month."""
    last = _month_end(day)
    target = day.replace(day=min(wanted, last))
    if target.isoweekday() == 6:
        return target.day - 1 if target.day > 1 else target.day + 2
    if target.isoweekday() == 7:
        return target.day + 1 if target.day < last else target.day - 2
    return target.day


def _day_of_month(field: str) -> Callable[[date], bool]:
    if field == "L":
        return lambda day: day.day == _month_end(day)
    if field == "LW":
        return lambda day: day.day == _nearest_weekday(day, 31)
    if field.endswith("W"):
        wanted = _number(field[:-1], 1, 31, [])
        return lambda day: wanted <= _month_end(day) and day.day == _nearest_weekday(day, wanted)
    values = _values(field, 1, 31)
    return lambda day: day.day in values


def _day_of_week(field: str) -> Callable[[date], bool]:
    if field == "L":
        return lambda day: _weekday(day) == 7
    if field.endswith("L"):
        last = _number(field[:-1], 1, 7, DAYS)
        return lambda day: _weekday(day) == last and day.day + 7 > _month_end(day)
    if "#" in field:
        name, _, nth_text = field.partition("#")
        wanted, nth = _number(name, 1, 7, DAYS), _number(nth_text, 1, 5, [])
        return lambda day: _weekday(day) == wanted and (day.day - 1) // 7 + 1 == nth
    values = _values(field, 1, 7, DAYS)
    return lambda day: _weekday(day) in values


def _cron(fields: str, zone: ZoneInfo) -> Cron:
    parts = fields.split()
    if len(parts) != 6:
        raise _bad(fields)
    minutes, hours, month_day, months, week_day, years = parts
    # One of the two day fields says "any day" with ?.
    if (month_day == "?") == (week_day == "?"):
        raise _bad("one of day-of-month and day-of-week must be ?")
    matches = _day_of_week(week_day) if month_day == "?" else _day_of_month(month_day)
    return Cron(
        sorted(_values(minutes, 0, 59)),
        sorted(_values(hours, 0, 23)),
        matches,
        _values(months, 1, 12, MONTHS),
        _values(years, 1970, 2199),
        zone,
    )


def parse(expression: str, zone_name: str) -> Expression:
    zone = zone_of(zone_name)
    if found := AT.fullmatch(expression):
        try:
            local = datetime.fromisoformat(found[1])
        except ValueError:
            raise _bad(expression) from None
        # A time the clocks jump over fires after the jump: a single time must not be lost.
        return At(instant(local, zone) or local.replace(tzinfo=zone).astimezone(UTC))
    if found := RATE.fullmatch(expression):
        period = int(found[1]) * UNITS[found[2]]
        if not timedelta() < period <= LONGEST_RATE:
            raise _bad(expression)
        return Rate(period)
    if found := CRON.fullmatch(expression):
        return _cron(found[1], zone)
    raise _bad(expression)

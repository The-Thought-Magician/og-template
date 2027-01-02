"""Times and durations in Azure's calls: ISO 8601 durations, times and timespans, and the stamps the
answers carry. A duration is read in whole seconds. A timespan is a duration counted back from
now, or a start and an end joined by `/`, where either side may be a duration."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.cloud.monitor.common import Problem

_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.(\d+))?S)?)?")
# The periods a metric alert may use, in seconds: one minute to one day.
ALERT_MIN = 60
ALERT_MAX = 86_400
# Longest text a duration or a time may be, so a number in it stays short enough to read.
MAX_TEXT = 64
# The longest duration, in seconds: twelve years, the longest retention the facts name.
MAX_SECONDS = 12 * 365 * 86_400
# Times outside these years are refused, so adding or taking a duration cannot leave the calendar.
MIN_YEAR = 1900
MAX_YEAR = 9_000


def seconds_of(text: object, what: str = "duration") -> int:
    """An ISO 8601 duration such as PT5M or P1D, in whole seconds. The Python client
    writes a timedelta as PT3600.0S, and a part of a second counts as a whole one. Zero, empty, or
    longer than twelve years is refused."""
    match = _DURATION.fullmatch(text) if isinstance(text, str) and len(text) <= MAX_TEXT else None
    if match is None or text in ("P", "PT"):
        raise Problem("invalid", f"The {what} must be an ISO 8601 duration, such as PT5M.")
    days, hours, minutes, seconds, part = (int(found or 0) for found in match.groups())
    total = ((days * 24 + hours) * 60 + minutes) * 60 + seconds + (1 if part else 0)
    if total <= 0:
        raise Problem("invalid", f"The {what} must be longer than zero.")
    if total > MAX_SECONDS:
        raise Problem("invalid", f"The {what} must be at most twelve years.")
    return total


def moment(text: Any, what: str = "time") -> datetime:
    """An ISO 8601 time. A time without a zone is taken as UTC. A year outside 1900 to 9000 is
    refused."""
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise Problem("invalid", f"The {what} must be an ISO 8601 time.")
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise Problem("invalid", f"The {what} must be an ISO 8601 time.") from None
    if not MIN_YEAR <= value.year <= MAX_YEAR:
        raise Problem("invalid", f"The {what} must be between the years 1900 and 9000.")
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def span_of(text: str, now: datetime) -> tuple[datetime, datetime]:
    """A timespan as (start, end). A bare duration ends now. Otherwise the two sides are a start and
    an end, and a side that is a duration is counted from the other side."""
    # The years are kept between 1900 and 9000, and a span is at most twelve years, so no sum or
    # difference below leaves the calendar.
    if "/" not in text:
        return now - timedelta(seconds=seconds_of(text, "timespan")), now
    first, _, second = text.partition("/")
    if first.startswith("P"):
        end = moment(second, "timespan end")
        start = end - timedelta(seconds=seconds_of(first, "timespan"))
    elif second.startswith("P"):
        start = moment(first, "timespan start")
        end = start + timedelta(seconds=seconds_of(second, "timespan"))
    else:
        start, end = moment(first, "timespan start"), moment(second, "timespan end")
    if end <= start:
        raise Problem("invalid", "The timespan ends before it starts.")
    return start, end


def stamp(at: datetime) -> str:
    """An instant in UTC, as Azure writes it: 2027-01-01T00:00:00Z."""
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def duration_text(seconds: int) -> str:
    """Seconds as an ISO 8601 duration that the clients read back: PT60S."""
    return f"PT{seconds}S"

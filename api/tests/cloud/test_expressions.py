from datetime import UTC, datetime

import pytest

from app.cloud.errors import CloudError
from app.cloud.expressions import parse

NEW_YORK = "America/New_York"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def following(expression: str, after: str, count: int = 1, zone: str = "UTC") -> list[str]:
    parsed, moment, found = parse(expression, zone), at(after), []
    for _ in range(count):
        later = parsed.next_after(moment, at("2026-01-01T00:00:00"))
        if later is None:
            break
        moment = later
        found.append(f"{moment:%Y-%m-%dT%H:%M}")
    return found


def test_at() -> None:
    assert following("at(2026-03-01T10:30:00)", "2026-01-01T00:00", 2) == ["2026-03-01T10:30"]
    assert following("at(2026-03-01T10:30:00)", "2026-01-01T00:00", zone="Asia/Kolkata") == [
        "2026-03-01T05:00"
    ]
    # 02:30 does not exist on 8 March in New York: it fires after the jump.
    assert following("at(2026-03-08T02:30:00)", "2026-01-01T00:00", zone=NEW_YORK) == [
        "2026-03-08T07:30"
    ]


def test_rate() -> None:
    assert following("rate(1 day)", "2025-12-01T00:00", 2) == [
        "2026-01-01T00:00",
        "2026-01-02T00:00",
    ]
    assert following("rate(5 minutes)", "2026-01-01T00:07") == ["2026-01-01T00:10"]
    assert following("rate(2 hours)", "2026-01-01T00:00") == ["2026-01-01T02:00"]


def test_cron_fields() -> None:
    def days(fields: str, count: int = 3) -> list[str]:
        found = following(f"cron(0 12 {fields})", "2026-01-01T00:00", count)
        return [value[5:10] for value in found]

    assert days("1,15 * ? *") == ["01-01", "01-15", "02-01"]
    assert days("10-11 MAR ? 2027") == ["03-10", "03-11"]
    assert days("*/10 * ? *") == ["01-01", "01-11", "01-21"]
    assert days("L * ? *") == ["01-31", "02-28", "03-31"]
    assert days("LW * ? *") == ["01-30", "02-27", "03-31"]
    # 3 January 2026 is a Saturday, 1 March and 1 February are Sundays.
    assert days("3W * ? *") == ["01-02", "02-03", "03-03"]
    assert days("1W FEB,MAR,AUG ? *") == ["02-02", "03-02", "08-03"]
    assert days("31W JAN,MAY ? *", 2) == ["01-30", "05-29"]
    assert days("31W FEB ? *") == []
    assert days("? * MON-TUE *") == ["01-05", "01-06", "01-12"]
    assert days("? * L *") == ["01-03", "01-10", "01-17"]
    assert days("? * 6L *") == ["01-30", "02-27", "03-27"]
    assert days("? * 3#2 *") == ["01-13", "02-10", "03-10"]
    assert days("? * FRI *", 1) == ["01-02"]
    assert following("cron(0/30 8,9 * * ? *)", "2026-01-01T08:10", 3) == [
        "2026-01-01T08:30",
        "2026-01-01T09:00",
        "2026-01-01T09:30",
    ]
    assert following("cron(0 0 1 1 ? 2199)", "2199-01-01T00:00") == []


def test_cron_over_the_spring_forward_gap_skips_the_day() -> None:
    assert following("cron(30 2 * * ? *)", "2026-03-07T00:00", 3, NEW_YORK) == [
        "2026-03-07T07:30",
        "2026-03-09T06:30",
        "2026-03-10T06:30",
    ]


def test_cron_in_the_repeated_hour_runs_once_at_the_second_time() -> None:
    assert following("cron(30 1 * * ? *)", "2026-10-31T00:00", 3, NEW_YORK) == [
        "2026-10-31T05:30",
        "2026-11-01T06:30",
        "2026-11-02T06:30",
    ]
    assert following("cron(0 9 * * ? *)", "2026-10-31T12:00", 3, NEW_YORK) == [
        "2026-10-31T13:00",
        "2026-11-01T14:00",
        "2026-11-02T14:00",
    ]


@pytest.mark.parametrize(
    "expression",
    [
        "every minute",
        "at(2026-13-01T00:00:00)",
        "rate(0 minutes)",
        "rate(1 week)",
        "rate(999999 days)",
        "cron(* * * *)",
        "cron(0 0 * * * *)",
        "cron(0 0 ? * ? *)",
        "cron(60 0 * * ? *)",
        "cron(0 24 * * ? *)",
        "cron(0 0 32 * ? *)",
        "cron(0 0 * FOO ? *)",
        "cron(0 0 ? * 8 *)",
        "cron(0 0 ? * 2#6 *)",
        "cron(0 0 * * ? 1969)",
        "cron(5-1 0 * * ? *)",
        "cron(*/0 0 * * ? *)",
        "cron(x 0 * * ? *)",
    ],
)
def test_bad_expressions(expression: str) -> None:
    with pytest.raises(CloudError):
        parse(expression, "UTC")


@pytest.mark.parametrize("zone", ["Mars/Base", "../etc", "America"])
def test_bad_time_zones(zone: str) -> None:
    with pytest.raises(CloudError):
        parse("rate(1 day)", zone)

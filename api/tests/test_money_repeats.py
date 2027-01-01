"""Repeating entries: the days a rule falls on, the entries made on the day and when a month is
opened, the daily job, the limit, and rules that end, are deleted or sit in an archived ledger."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from test_teams import Join, add, make_team

from app.config import Settings
from app.jobs import Services
from app.models import MoneyEntry, MoneyRepeat
from app.money import due, repeats
from app.money.due import make_due, occurrence, occurrences, today
from app.money.repeats import make_repeats


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


def pin(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    """Makes today the given day in every module that asks for it."""
    for module in (due, repeats):
        monkeypatch.setattr(module, "today", lambda day=day: day)


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, str]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: item["id"] for item in shown["categories"]}


async def rule(client: AsyncClient, ledger: str, **extra: object) -> Response:
    food = (await categories_of(client, ledger))["Food"]
    body: dict[str, Any] = {
        "every": "week",
        "from": "2027-01-01",
        "kind": "spending",
        "amount": 500,
        "category": food,
        "what": "Milk",
        **extra,
    }
    return await client.post(f"/api/ledgers/{ledger}/repeats", json=body)


async def made_days(app: FastAPI, ledger: str) -> list[str]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(MoneyEntry.day)
            .where(MoneyEntry.ledger_id == UUID(ledger), MoneyEntry.source == "repeat")
            .order_by(MoneyEntry.day)
        )
        return [day.isoformat() for day in found]


def test_a_weekly_rule_falls_on_the_same_weekday() -> None:
    assert occurrence("week", date(2027, 1, 1), 5) == date(2027, 2, 5)


def test_a_monthly_rule_from_the_31st_falls_on_the_last_day_of_a_short_month() -> None:
    start = date(2027, 1, 31)
    assert [occurrence("month", start, n) for n in range(4)] == [
        date(2027, 1, 31),
        date(2027, 2, 28),
        date(2027, 3, 31),
        date(2027, 4, 30),
    ]


def test_a_yearly_rule_from_the_29th_of_february_falls_on_the_28th_in_other_years() -> None:
    start = date(2028, 2, 29)
    assert occurrence("year", start, 1) == date(2029, 2, 28)
    assert occurrence("year", start, 4) == date(2032, 2, 29)


def test_the_days_of_a_rule_in_a_window_respect_its_first_and_last_day() -> None:
    start = date(2027, 1, 1)
    assert occurrences("week", start, None, date(2027, 1, 10), date(2027, 1, 31)) == [
        date(2027, 1, 15),
        date(2027, 1, 22),
        date(2027, 1, 29),
    ]
    assert occurrences("week", start, date(2027, 1, 20), date(2027, 1, 10), date(2027, 1, 31)) == [
        date(2027, 1, 15),
    ]
    assert occurrences("month", start, None, date(2027, 3, 2), date(2027, 2, 1)) == []


async def test_a_rule_is_made_and_listed_with_its_first_and_last_day(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    made = await rule(ada, ledger, until="2027-06-01")
    assert made.status_code == 201, made.text
    assert made.json()["from"] == "2027-01-01"
    assert made.json()["until"] == "2027-06-01"
    assert made.json()["split"] is None
    listed = (await ada.get(f"/api/ledgers/{ledger}/repeats")).json()
    assert [item["what"] for item in listed] == ["Milk"]


async def test_a_rule_is_checked_before_it_is_made(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    assert (await rule(ada, ledger, until="2026-12-31")).status_code == 422
    assert (await rule(ada, ledger, kind="income")).status_code == 422
    assert (await rule(ada, ledger, paid_by=str(UUID(int=9)))).status_code == 422
    assert (
        await rule(
            ada, ledger, split={"mode": "exact", "people": [{"user": str(UUID(int=9)), "value": 1}]}
        )
    ).status_code == 422
    assert (await rule(ada, ledger, every="day")).status_code == 422
    outside = {
        "every": "week",
        "from": "2027-01-01",
        "kind": "spending",
        "amount": 5,
        "category": str(UUID(int=1)),
        "what": "x",
    }
    assert (await bob.post(f"/api/ledgers/{ledger}/repeats", json=outside)).status_code == 403
    carol = await join("carol")
    assert (await carol.post(f"/api/ledgers/{ledger}/repeats", json=outside)).status_code == 404
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await rule(ada, ledger)).status_code == 409


async def test_opening_a_month_makes_the_days_that_have_come_once(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 2, 10))
    first = await ada.post(f"/api/ledgers/{ledger}/months/2027-02/open")
    assert first.json() == {"made": 1}
    again = await ada.post(f"/api/ledgers/{ledger}/months/2027-02/open")
    assert again.json() == {"made": 0}
    listed = (await ada.get(f"/api/ledgers/{ledger}/entries", params={"month": "2027-02"})).json()
    assert listed["count"] == 1
    assert listed["entries"][0]["day"] == "2027-02-05"
    assert listed["entries"][0]["source"] == "repeat"
    assert await made_days(app, ledger) == ["2027-02-05"]


async def test_reading_a_month_makes_nothing_until_it_is_opened(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 2, 10))
    await ada.get(f"/api/ledgers/{ledger}/budgets", params={"month": "2027-02"})
    await ada.get(f"/api/ledgers/{ledger}/entries", params={"month": "2027-02"})
    assert await made_days(app, ledger) == []
    await ada.post(f"/api/ledgers/{ledger}/months/2027-02/open")
    assert await made_days(app, ledger) == ["2027-02-05"]


async def test_a_bad_month_or_a_viewer_cannot_open_a_month(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    assert (await ada.post(f"/api/ledgers/{ledger}/months/2027-13/open")).status_code == 422
    assert (await bob.post(f"/api/ledgers/{ledger}/months/2027-02/open")).status_code == 403
    carol = await join("carol")
    assert (await carol.post(f"/api/ledgers/{ledger}/months/2027-02/open")).status_code == 404


async def test_a_month_that_has_not_come_makes_nothing(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 1, 10))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-02/open")
    assert await made_days(app, ledger) == []


async def test_a_monthly_rule_from_the_31st_is_made_on_the_last_day_of_february(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger, every="month", **{"from": "2027-01-31"})
    pin(monkeypatch, date(2027, 3, 31))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-02/open")
    assert await made_days(app, ledger) == ["2027-02-28"]
    await ada.post(f"/api/ledgers/{ledger}/months/2027-03/open")
    assert await made_days(app, ledger) == ["2027-02-28", "2027-03-31"]


async def test_the_job_makes_the_last_31_days_once_and_no_later_ones(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger, until="2027-02-28")
    await rule(ada, ledger, **{"from": "2027-03-01"}, what="Later")
    services = Services(app.state.sessions, None, app.state.settings)  # type: ignore[arg-type]
    pin(monkeypatch, date(2027, 2, 12))
    await make_repeats(services, {})
    await make_repeats(services, {})
    assert await made_days(app, ledger) == [
        "2027-01-15",
        "2027-01-22",
        "2027-01-29",
        "2027-02-05",
        "2027-02-12",
    ]


async def test_the_job_makes_what_the_last_31_days_missed_and_not_older_days(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger, **{"from": "2026-11-01"})
    services = Services(app.state.sessions, None, app.state.settings)  # type: ignore[arg-type]
    pin(monkeypatch, date(2027, 1, 20))
    await make_repeats(services, {})
    # The first day of the 31 is 2026-12-21, today's 2027-01-20, so 2026-12-20 is left out.
    assert await made_days(app, ledger) == [
        "2026-12-27",
        "2027-01-03",
        "2027-01-10",
        "2027-01-17",
    ]


async def test_the_job_catches_up_a_rule_that_ended_inside_the_31_days(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger, **{"from": "2026-11-01"}, until="2027-01-05")
    await rule(ada, ledger, **{"from": "2026-11-01"}, until="2026-12-15", what="Ended")
    services = Services(app.state.sessions, None, app.state.settings)  # type: ignore[arg-type]
    pin(monkeypatch, date(2027, 1, 20))
    await make_repeats(services, {})
    assert await made_days(app, ledger) == ["2026-12-27", "2027-01-03"]


async def test_the_job_does_nothing_when_money_is_off(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 1, 8))
    app.state.settings.money_enabled = False
    services = Services(app.state.sessions, None, app.state.settings)  # type: ignore[arg-type]
    await make_repeats(services, {})
    assert await made_days(app, ledger) == []


async def test_a_repeat_that_ended_or_is_in_an_archived_ledger_makes_nothing(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger, until="2027-01-07")
    pin(monkeypatch, date(2027, 1, 15))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert await made_days(app, ledger) == ["2027-01-01"]
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    async with app.state.sessions() as session:
        assert await make_due(session, UUID(ledger), date(2027, 1, 1), date(2027, 2, 28)) == 0


async def test_a_deleted_rule_keeps_its_entries_and_makes_no_more(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    made = (await rule(ada, ledger)).json()
    pin(monkeypatch, date(2027, 1, 3))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert (await bob.delete(f"/api/repeats/{made['id']}")).status_code == 204
    assert (await ada.delete(f"/api/repeats/{made['id']}")).status_code == 404
    assert (await ada.get(f"/api/ledgers/{ledger}/repeats")).json() == []
    pin(monkeypatch, date(2027, 1, 20))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    async with app.state.sessions() as session:
        kept = await session.scalar(
            select(func.count()).select_from(MoneyEntry).where(MoneyEntry.repeat_id.is_(None))
        )
        assert kept == 1
        assert await session.scalar(select(func.count()).select_from(MoneyRepeat)) == 0


async def test_a_repeat_with_a_split_makes_its_shares(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    me = (await ada.get("/api/auth/me")).json()["id"]
    partner = (await bob.get("/api/auth/me")).json()["id"]
    await rule(
        ada,
        ledger,
        amount=1001,
        paid_by=me,
        split={"mode": "equal", "people": [{"user": me}, {"user": partner}]},
    )
    pin(monkeypatch, date(2027, 1, 3))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    shown = (await ada.get(f"/api/ledgers/{ledger}/entries", params={"month": "2027-01"})).json()
    assert shown["entries"][0]["shares"] == [
        {"user_id": me, "amount": 501},
        {"user_id": partner, "amount": 500},
    ]


async def test_the_ledger_limit_stops_the_repeats_and_the_rest_wait(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    monkeypatch.setattr(due, "MAX_ENTRIES", 1)
    pin(monkeypatch, date(2027, 1, 31))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert await made_days(app, ledger) == ["2027-01-01"]
    monkeypatch.setattr(due, "MAX_ENTRIES", 100)
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert len(await made_days(app, ledger)) == 5


async def test_a_call_with_nothing_due_makes_nothing(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    async with app.state.sessions() as session:
        assert await make_due(session, UUID(ledger), date(2027, 2, 2), date(2027, 2, 1)) == 0
        assert await make_due(session, UUID(ledger), date(2027, 2, 2), date(2027, 2, 3)) == 0


async def test_a_repeat_split_is_a_spending_and_names_who_paid(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    me = (await ada.get("/api/auth/me")).json()["id"]
    split = {"mode": "equal", "people": [{"user": me}]}
    no_payer = await rule(ada, ledger, split=split)
    assert no_payer.status_code == 422
    assert no_payer.json()["detail"] == "Say who paid."
    pay = (await categories_of(ada, ledger))["Income"]
    income = await rule(ada, ledger, kind="income", category=pay, paid_by=me, split=split)
    assert income.status_code == 422
    assert income.json()["detail"] == "Only a spending can be split."
    assert (await rule(ada, ledger, paid_by=me, split=split)).status_code == 201


async def ids_by_day(client: AsyncClient, ledger: str, month: str) -> dict[str, str]:
    listed = (await client.get(f"/api/ledgers/{ledger}/entries", params={"month": month})).json()
    return {entry["day"]: entry["id"] for entry in listed["entries"]}


async def test_a_deleted_repeat_entry_is_not_made_again_when_the_month_is_opened(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 1, 8))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    entry = (await ids_by_day(ada, ledger, "2027-01"))["2027-01-01"]
    assert (await ada.delete(f"/api/entries/{entry}")).status_code == 204
    again = await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert again.json() == {"made": 0}
    assert await made_days(app, ledger) == ["2027-01-08"]


async def test_a_moved_repeat_entry_is_not_made_again_on_its_old_day(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 1, 8))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    entry = (await ids_by_day(ada, ledger, "2027-01"))["2027-01-01"]
    moved = await ada.post(f"/api/entries/{entry}", json={"day": "2027-01-03"})
    assert moved.status_code == 200
    again = await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    assert again.json() == {"made": 0}
    assert await made_days(app, ledger) == ["2027-01-03", "2027-01-08"]


async def test_a_repeat_entry_can_be_moved_onto_a_day_another_one_is_on(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await rule(ada, ledger)
    pin(monkeypatch, date(2027, 1, 8))
    await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")
    later = (await ids_by_day(ada, ledger, "2027-01"))["2027-01-08"]
    moved = await ada.post(f"/api/entries/{later}", json={"day": "2027-01-01"})
    assert moved.status_code == 200
    assert (await ada.post(f"/api/ledgers/{ledger}/months/2027-01/open")).json() == {"made": 0}
    listed = (await ada.get(f"/api/ledgers/{ledger}/entries", params={"month": "2027-01"})).json()
    assert listed["count"] == 2


def test_today_is_the_utc_day() -> None:
    assert today() == datetime.now(UTC).date()

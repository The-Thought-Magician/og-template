"""Bank files: reading the days, amounts and texts, guessing the columns, the look with its
already-here lines and proposed categories, the import, and who may look at or import a file."""

import json
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import MoneyEntry
from app.money import bank_csv
from app.money.bank_csv import Plan, guess, guess_order, money_of, parse_day
from app.tables.csv_read import read_sheet

STATEMENT = (
    b"Date,Description,Amount\n"
    b"2027-01-05,Swiggy order,-450.00\n"
    b"2027-01-06,Salary,50000.00\n"
    b"2027-01-07,Swiggy order,-120.50\n"
    b"2027-01-08,Mystery,\n"
    b"\n"
)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


def test_a_day_is_read_in_iso_or_in_the_order_given() -> None:
    assert parse_day("2027-01-05", None) == (date(2027, 1, 5), False)
    assert parse_day("13/02/2027", None) == (date(2027, 2, 13), False)
    assert parse_day("02/13/2027", None) == (date(2027, 2, 13), False)
    assert parse_day("01/02/2027", None) == (None, True)
    assert parse_day("01/02/2027", "dmy") == (date(2027, 2, 1), False)
    assert parse_day("01.02.2027", "mdy") == (date(2027, 1, 2), False)


@pytest.mark.parametrize("value", ["2027-02-30", "13/13/2027", "13/13", "14/15/2027", "soon", ""])
def test_a_day_that_is_not_a_day_is_not_read(value: str) -> None:
    assert parse_day(value, None) == (None, False)


def test_the_order_of_days_is_guessed_from_a_part_above_twelve() -> None:
    assert guess_order(["13/02/2027", "01/02/2027"]) == "dmy"
    assert guess_order(["01/02/2027", "02/13/2027"]) == "mdy"
    assert guess_order(["01/02/2027"]) is None
    assert guess_order(["2027-01-05"]) is None


@pytest.mark.parametrize(
    ("text", "minor", "negative"),
    [
        ("-450.00", 45000, True),
        ("(12.5)", 1250, True),
        ("12", 1200, False),
        ("1,000.5", 100050, False),
    ],
)
def test_an_amount_is_read_with_its_sign(text: str, minor: int, negative: bool) -> None:
    assert money_of(text, 2) == (minor, negative)


@pytest.mark.parametrize("text", ["abc", "-0", "0", "1.234"])
def test_an_amount_that_is_not_read_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        money_of(text, 2)


def test_a_file_guesses_its_columns_and_refuses_what_it_cannot_read() -> None:
    sheet = read_sheet(STATEMENT)
    assert guess(sheet) == Plan(day=0, text=1, amount=2, order=None)
    inout = read_sheet(b"Day,Details,Paid in,Paid out\n2027-01-05,Shop,,450\n")
    assert guess(inout) == Plan.model_validate({"day": 0, "text": 1, "in": 2, "out": 3})
    assert guess(read_sheet(b"Name,Note\nAda,hi\n")) is None
    assert guess(read_sheet(b"Day,Text\n2027-01-05,hi\n")) is None
    assert guess(read_sheet(b"Day,Text,Other\n2027-01-05,hi,x\n")) is None
    assert guess(read_sheet(b"Day,Amount\n2027-01-05,-5\n")) is None
    assert guess(read_sheet(b"Day,Text,Paid in\n2027-01-05,hi,5\n")) == Plan(
        day=0, text=1, amount=2, order=None
    )


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Bank", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, str]:
    shown_ledger = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: item["id"] for item in shown_ledger["categories"]}


def framed(plan: bytes, raw: bytes) -> bytes:
    """A body with its plan: the plan's length in four bytes, the plan as text, then the file."""
    return len(plan).to_bytes(4, "big") + plan + raw


async def look(
    client: AsyncClient, ledger: str, raw: bytes, plan: dict[str, Any] | None = None
) -> Response:
    plan_text = b"" if plan is None else json.dumps(plan).encode()
    return await client.post(f"/api/ledgers/{ledger}/csv/look", content=framed(plan_text, raw))


async def imports(client: AsyncClient, ledger: str, raw: bytes, plan: dict[str, Any]) -> Response:
    return await client.post(
        f"/api/ledgers/{ledger}/csv/import", content=framed(json.dumps(plan).encode(), raw)
    )


async def count_entries(app: FastAPI, ledger: str, source: str) -> int:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(MoneyEntry.id).where(
                MoneyEntry.ledger_id == UUID(ledger), MoneyEntry.source == source
            )
        )
        return len(list(found))


async def test_a_look_guesses_the_plan_and_marks_what_is_already_here(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 45000,
            "day": "2027-01-05",
            "category": categories["Food"],
            "what": "Swiggy order",
        },
    )
    looked = (await look(ada, ledger, STATEMENT)).json()
    assert looked["rows"] == 4
    assert looked["plan"] == {
        "day": 0,
        "text": 1,
        "amount": 2,
        "in": None,
        "out": None,
        "order": None,
        "also": [],
        "categories": {},
        "spending_category": categories["Other"],
        "income_category": categories["Income"],
    }
    assert looked["counts"] == {"new": 2, "already_here": 1, "invalid": 1}
    first, salary, second, mystery = looked["lines"]
    assert (first["status"], first["category"], first["amount"]) == (
        "already_here",
        categories["Food"],
        "450.00",
    )
    assert first["kind"] == "spending"
    assert (salary["status"], salary["category"], salary["kind"]) == (
        "new",
        categories["Income"],
        "income",
    )
    assert second["status"] == "new"
    assert second["category"] == categories["Food"]
    assert (mystery["status"], mystery["problem"]) == ("invalid", "The line has no amount.")
    assert looked["needs_order"] is False
    assert [column["title"] for column in looked["columns"]] == ["Date", "Description", "Amount"]
    assert looked["columns"][1]["samples"] == ["Swiggy order", "Salary", "Swiggy order"]


async def test_two_equal_lines_stay_two_when_one_is_already_here(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 45000,
            "day": "2027-01-05",
            "category": categories["Food"],
            "what": "Swiggy order",
        },
    )
    twice = (
        b"Date,Description,Amount\n"
        b"2027-01-05,Swiggy order,-450.00\n"
        b"2027-01-05,Swiggy order,-450.00\n"
    )
    looked = (await look(ada, ledger, twice)).json()
    assert [item["status"] for item in looked["lines"]] == ["already_here", "new"]


async def test_the_import_makes_the_new_lines_and_the_ticked_ones(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 45000,
            "day": "2027-01-05",
            "category": categories["Food"],
            "what": "Swiggy order",
        },
    )
    plan = {
        "day": 0,
        "text": 1,
        "amount": 2,
        "also": [0],
        "categories": {"1": categories["Income"]},
    }
    made = await imports(ada, ledger, STATEMENT, plan)
    assert made.status_code == 201, made.text
    assert made.json() == {"imported": 3, "left_out": {"already_here": 0, "invalid": 1}}
    assert await count_entries(app, ledger, "csv") == 3
    again = (await look(ada, ledger, STATEMENT)).json()
    assert again["counts"] == {"new": 0, "already_here": 3, "invalid": 1}


async def test_already_here_lines_are_left_out_unless_ticked(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 45000,
            "day": "2027-01-05",
            "category": categories["Food"],
            "what": "Swiggy order",
        },
    )
    plan = {"day": 0, "text": 1, "amount": 2, "categories": {"1": categories["Income"]}}
    made = (await imports(ada, ledger, STATEMENT, plan)).json()
    assert made == {"imported": 2, "left_out": {"already_here": 1, "invalid": 1}}


async def test_a_file_needs_the_day_order_when_a_day_could_be_either(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    raw = b"Date,Text,Amount\n01/02/2027,Coffee,-50\n"
    looked = (await look(ada, ledger, raw)).json()
    assert looked["needs_order"] is True
    assert (
        looked["lines"][0]["problem"]
        == "Say whether the day or the month comes first in this file."
    )
    plan = {"day": 0, "text": 1, "amount": 2, "categories": {"0": categories["Food"]}}
    refused = await imports(ada, ledger, raw, plan)
    assert refused.status_code == 422
    chosen = {**plan, "order": "mdy"}
    made = await imports(ada, ledger, raw, chosen)
    assert made.json()["imported"] == 1
    async with app.state.sessions() as session:
        day = await session.scalar(select(MoneyEntry.day).where(MoneyEntry.source == "csv"))
    assert day == date(2027, 1, 2)


async def test_in_and_out_columns_make_income_and_spending(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    raw = (
        b"Day,Details,Paid in,Paid out\n"
        b"2027-01-05,Shop,,450\n"
        b"2027-01-06,Gift,5000,\n"
        b"2027-01-07,Both,1,2\n"
        b"2027-01-08,Neither,,\n"
        b"2027-13-08,Bad day,,5\n"
    )
    plan = {
        "day": 0,
        "text": 1,
        "in": 2,
        "out": 3,
        "categories": {"0": categories["Food"], "1": categories["Income"]},
    }
    looked = (await look(ada, ledger, raw, plan)).json()
    problems = [item["problem"] for item in looked["lines"]]
    assert problems[2] == "The line has an amount in one of its two columns only."
    assert problems[3] == "The line has an amount in one of its two columns only."
    assert problems[4] == "The day is not one we can read."
    assert (looked["lines"][0]["kind"], looked["lines"][0]["amount"]) == ("spending", "450.00")
    assert (looked["lines"][1]["kind"], looked["lines"][1]["amount"]) == ("income", "5000.00")
    made = await imports(ada, ledger, raw, plan)
    assert made.json() == {"imported": 2, "left_out": {"already_here": 0, "invalid": 3}}


async def test_a_plan_that_names_no_usable_column_is_refused(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    assert (await look(ada, ledger, STATEMENT, {"day": 0, "text": 1})).status_code == 422
    assert (
        await look(ada, ledger, STATEMENT, {"day": 0, "text": 1, "amount": 2, "in": 2, "out": 2})
    ).status_code == 422
    assert (
        await look(ada, ledger, STATEMENT, {"day": 0, "text": 1, "amount": 9})
    ).status_code == 422
    assert (await look(ada, ledger, STATEMENT, {"day": 0, "text": 1, "in": 2})).status_code == 422
    assert (
        await look(ada, ledger, STATEMENT, {"day": 0, "text": 1, "in": 2, "out": 9})
    ).status_code == 422
    garbled = await ada.post(
        f"/api/ledgers/{ledger}/csv/look", content=framed(b"{not json", STATEMENT)
    )
    assert garbled.status_code == 422
    assert garbled.json()["detail"] == "The plan is not readable."


async def test_a_file_with_no_plan_to_guess_is_looked_at_without_lines(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    looked = (await look(ada, ledger, b"Name,Note\nAda,hi\n")).json()
    assert looked["plan"] is None
    assert looked["lines"] == []
    assert looked["counts"] == {"new": 0, "already_here": 0, "invalid": 0}
    refused = await ada.post(
        f"/api/ledgers/{ledger}/csv/import", content=framed(b"{}", b"Name,Note\nAda,hi\n")
    )
    assert refused.status_code == 422


async def test_lines_with_no_text_or_a_bad_day_are_left_out(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    raw = b"Date,Text,Amount\n2027-01-05,,-5\n2027-02-30,Shop,-5\n"
    looked = (await look(ada, ledger, raw)).json()
    assert [item["problem"] for item in looked["lines"]] == [
        "The line has no text.",
        "The day is not one we can read.",
    ]


async def test_a_category_of_the_wrong_kind_or_archived_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(f"/api/categories/{categories['Fun']}", json={"archived": True})
    income = {"day": 0, "text": 1, "amount": 2, "categories": {"0": categories["Income"]}}
    assert (await imports(ada, ledger, STATEMENT, income)).status_code == 422
    archived = {"day": 0, "text": 1, "amount": 2, "categories": {"0": categories["Fun"]}}
    assert (await imports(ada, ledger, STATEMENT, archived)).status_code == 422


async def test_the_ledger_limit_and_an_archived_ledger_stop_the_import(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    plan = {
        "day": 0,
        "text": 1,
        "amount": 2,
        "categories": {"0": categories["Food"], "1": categories["Income"], "2": categories["Food"]},
    }
    monkeypatch.setattr(bank_csv, "MAX_ENTRIES", 2)
    full = await imports(ada, ledger, STATEMENT, plan)
    assert full.status_code == 409
    monkeypatch.setattr(bank_csv, "MAX_ENTRIES", 100_000)
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await imports(ada, ledger, STATEMENT, plan)).status_code == 409
    assert (await look(ada, ledger, STATEMENT)).status_code == 200


async def test_a_viewer_looks_nowhere_and_an_outsider_sees_nothing(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    assert (await look(bob, ledger, STATEMENT)).status_code == 403
    assert (await look(carol, ledger, STATEMENT)).status_code == 404
    assert (
        await imports(bob, ledger, STATEMENT, {"day": 0, "text": 1, "amount": 2})
    ).status_code == 403
    assert (await look(ada, str(uuid4()), STATEMENT)).status_code == 404


async def test_the_category_a_text_was_filed_under_most_is_proposed(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    for day, title in (
        ("2027-01-01", "Food"),
        ("2027-01-02", "Food"),
        ("2027-01-03", "Fun"),
        ("2027-01-04", "Food"),
        ("2027-01-05", "Transport"),
    ):
        await ada.post(
            f"/api/ledgers/{ledger}/entries",
            json={
                "kind": "spending",
                "amount": 100,
                "day": day,
                "category": categories[title],
                "what": "Coffee",
            },
        )
    raw = b"Date,Text,Amount\n2027-02-01,Coffee,-1\n"
    looked = (await look(ada, ledger, raw)).json()
    assert looked["lines"][0]["category"] == categories["Food"]


async def test_a_proposal_in_an_archived_category_is_not_made(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 100,
            "day": "2027-01-01",
            "category": categories["Fun"],
            "what": "Coffee",
        },
    )
    await ada.post(f"/api/categories/{categories['Fun']}", json={"archived": True})
    looked = (await look(ada, ledger, b"Date,Text,Amount\n2027-02-01,Coffee,-1\n")).json()
    assert looked["lines"][0]["category"] == categories["Other"]


async def test_a_body_is_a_plan_and_a_file_and_a_broken_one_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    bodies = [
        b"\x00\x00",
        b"\x00\x00\x00\x09{}",
        framed(b"\xff\xfe", STATEMENT),
    ]
    for body in bodies:
        response = await ada.post(f"/api/ledgers/{ledger}/csv/look", content=body)
        assert response.status_code == 422, body
        assert response.json()["detail"] == "The plan is not readable."
        imported = await ada.post(f"/api/ledgers/{ledger}/csv/import", content=body)
        assert imported.status_code == 422, body
    no_plan = await ada.post(f"/api/ledgers/{ledger}/csv/import", content=framed(b"", STATEMENT))
    assert no_plan.status_code == 422
    assert no_plan.json()["detail"] == "The plan is not readable."


async def test_a_line_with_no_proposal_takes_the_other_or_income_category(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    raw = b"Date,Description,Amount\n2027-01-09,Corner shop,-75.00\n2027-01-10,Refund,100.00\n"
    looked = (await look(ada, ledger, raw)).json()
    categories = await categories_of(ada, ledger)
    assert looked["plan"]["spending_category"] == categories["Other"]
    assert looked["plan"]["income_category"] == categories["Income"]
    assert [line["category"] for line in looked["lines"]] == [
        categories["Other"],
        categories["Income"],
    ]
    imported = await imports(ada, ledger, raw, looked["plan"] | {"also": []})
    assert imported.status_code == 201, imported.text
    assert imported.json()["imported"] == 2
    listed = (await ada.get(f"/api/ledgers/{ledger}/entries")).json()["entries"]
    assert sorted(entry["category_id"] for entry in listed) == sorted(
        [categories["Other"], categories["Income"]]
    )


async def test_a_plan_can_name_the_categories_its_lines_go_to(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    raw = b"Date,Description,Amount\n2027-01-09,Corner shop,-75.00\n"
    plan = {"day": 0, "text": 1, "amount": 2, "spending_category": categories["Food"]}
    imported = await imports(ada, ledger, raw, plan)
    assert imported.status_code == 201, imported.text
    listed = (await ada.get(f"/api/ledgers/{ledger}/entries")).json()["entries"]
    assert [entry["category_id"] for entry in listed] == [categories["Food"]]


async def test_a_line_with_no_open_category_of_its_kind_stops_the_import(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    for title in ("Other", "Income"):
        archived = await ada.post(f"/api/categories/{categories[title]}", json={"archived": True})
        assert archived.status_code == 200
    raw = b"Date,Description,Amount\n2027-01-09,Corner shop,-75.00\n"
    plan = {"day": 0, "text": 1, "amount": 2}
    refused = await imports(ada, ledger, raw, plan)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Pick an open category of the line's kind for row 0."
    assert await count_entries(app, ledger, "csv") == 0

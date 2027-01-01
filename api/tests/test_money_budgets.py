"""Budgets: setting and removing them, the month answer with what is carried, spent and left,
and the warnings at 80 and 100 per cent."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_teams import Join, add, make_team

from app.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Home", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, str]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: item["id"] for item in shown["categories"]}


async def spend(client: AsyncClient, ledger: str, category: str, amount: int, day: str) -> None:
    response = await client.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": amount,
            "day": day,
            "category": category,
            "what": "Thing",
        },
    )
    assert response.status_code == 201, response.text


async def budget(
    client: AsyncClient, ledger: str, category: str, month: str, amount: int, carry: bool = False
) -> dict[str, Any]:
    response = await client.post(
        f"/api/ledgers/{ledger}/budgets",
        json={"category": category, "month": month, "amount": amount, "carry_over": carry},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def row(client: AsyncClient, ledger: str, month: str, title: str) -> dict[str, Any]:
    shown = (await client.get(f"/api/ledgers/{ledger}/budgets", params={"month": month})).json()
    return next(item for item in shown["rows"] if item["title"] == title)


async def test_a_budget_is_set_and_changed_for_its_month(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    first = await budget(ada, ledger, food, "2027-01", 10000, carry=True)
    assert first["month"] == "2027-01"
    assert first["amount"] == 10000
    assert first["carry_over"] is True
    again = await budget(ada, ledger, food, "2027-01", 20000)
    assert again["id"] == first["id"]
    assert again["amount"] == 20000
    assert again["carry_over"] is False


@pytest.mark.parametrize(
    ("category", "month", "amount"),
    [
        ("income", "2027-01", 100),
        ("missing", "2027-01", 100),
        ("food", "2027-13", 100),
        ("food", "2027-01", -1),
    ],
)
async def test_a_budget_is_for_an_open_spending_category_with_a_sane_month_and_amount(
    app: FastAPI, join: Join, category: str, month: str, amount: int
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    chosen = {"income": categories["Income"], "food": categories["Food"], "missing": str(uuid4())}[
        category
    ]
    response = await ada.post(
        f"/api/ledgers/{ledger}/budgets",
        json={"category": chosen, "month": month, "amount": amount},
    )
    assert response.status_code == 422


async def test_an_archived_category_takes_no_budget(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    fun = (await categories_of(ada, ledger))["Fun"]
    await ada.post(f"/api/categories/{fun}", json={"archived": True})
    response = await ada.post(
        f"/api/ledgers/{ledger}/budgets", json={"category": fun, "month": "2027-01", "amount": 5}
    )
    assert response.status_code == 422


async def test_budgets_are_refused_for_viewers_outsiders_and_archived_ledgers(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await add(app, team, "bob", "viewer")
    body = {"category": food, "month": "2027-01", "amount": 5}
    assert (await bob.post(f"/api/ledgers/{ledger}/budgets", json=body)).status_code == 403
    assert (await carol.post(f"/api/ledgers/{ledger}/budgets", json=body)).status_code == 404
    assert (
        await bob.get(f"/api/ledgers/{ledger}/budgets", params={"month": "2027-01"})
    ).status_code == 200
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await ada.post(f"/api/ledgers/{ledger}/budgets", json=body)).status_code == 409


async def test_the_month_answer_lists_spending_categories_with_what_is_left(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    made = await budget(ada, ledger, food, "2027-01", 1000)
    await spend(ada, ledger, food, 300, "2027-01-04")
    await spend(ada, ledger, food, 200, "2027-02-04")
    shown = (await ada.get(f"/api/ledgers/{ledger}/budgets", params={"month": "2027-01"})).json()
    assert shown["month"] == "2027-01"
    assert [item["title"] for item in shown["rows"]] == [
        "Food",
        "Home",
        "Transport",
        "Health",
        "Fun",
        "Work",
        "Other",
    ]
    food_row = shown["rows"][0]
    assert food_row == {
        "category_id": food,
        "title": "Food",
        "colour": "orange",
        "archived": False,
        "budget": 1000,
        "carried": 0,
        "spent": 300,
        "left": 700,
        "near": False,
        "over": False,
        "budget_id": made["id"],
        "carry_over": False,
        "from": "2027-01",
    }
    home = shown["rows"][1]
    assert (home["budget"], home["left"], home["spent"]) == (None, None, 0)
    assert (home["near"], home["over"]) == (False, False)


async def test_a_budget_is_not_in_force_before_its_month(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await budget(ada, ledger, food, "2027-02", 1000)
    before = await row(ada, ledger, "2027-01", "Food")
    assert before["budget"] is None
    during = await row(ada, ledger, "2027-02", "Food")
    assert during["budget"] == 1000


async def test_the_warnings_come_at_more_than_80_and_more_than_100_per_cent(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await budget(ada, ledger, food, "2027-01", 1000)
    await spend(ada, ledger, food, 800, "2027-01-02")
    exactly_80 = await row(ada, ledger, "2027-01", "Food")
    assert (exactly_80["near"], exactly_80["over"]) == (False, False)
    await spend(ada, ledger, food, 1, "2027-01-03")
    above_80 = await row(ada, ledger, "2027-01", "Food")
    assert (above_80["near"], above_80["over"]) == (True, False)
    await spend(ada, ledger, food, 200, "2027-01-04")
    over = await row(ada, ledger, "2027-01", "Food")
    assert (over["near"], over["over"], over["left"]) == (True, True, -1)


async def test_money_not_spent_is_carried_into_the_next_months(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await budget(ada, ledger, food, "2027-01", 1000, carry=True)
    await spend(ada, ledger, food, 300, "2027-01-04")
    await spend(ada, ledger, food, 200, "2027-02-04")
    february = await row(ada, ledger, "2027-02", "Food")
    assert february["carried"] == 700
    assert february["left"] == 1500
    march = await row(ada, ledger, "2027-03", "Food")
    assert march["carried"] == 1500
    assert march["left"] == 2500


async def test_an_overspend_is_carried_as_less_money(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await budget(ada, ledger, food, "2027-01", 100, carry=True)
    await spend(ada, ledger, food, 300, "2027-01-04")
    february = await row(ada, ledger, "2027-02", "Food")
    assert february["carried"] == -200
    assert february["left"] == -100
    assert february["over"] is True


async def test_carry_starts_from_the_month_the_budget_holds_from(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    await spend(ada, ledger, food, 999, "2026-12-20")
    await budget(ada, ledger, food, "2027-01", 1000, carry=True)
    await spend(ada, ledger, food, 200, "2027-01-04")
    await budget(ada, ledger, food, "2027-02", 500, carry=True)
    await spend(ada, ledger, food, 100, "2027-02-10")
    march = await row(ada, ledger, "2027-03", "Food")
    assert march["budget"] == 500
    assert march["carried"] == 400
    assert march["left"] == 900


async def test_a_budget_can_be_removed(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    made: dict[str, Any] = await budget(ada, ledger, food, "2027-01", 1000)
    assert (await ada.delete(f"/api/budgets/{made['id']}")).status_code == 204
    assert (await ada.delete(f"/api/budgets/{made['id']}")).status_code == 404
    assert (await row(ada, ledger, "2027-01", "Food"))["budget"] is None


async def test_the_month_must_be_written_as_a_month(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    response = await ada.get(f"/api/ledgers/{ledger}/budgets", params={"month": "January"})
    assert response.status_code == 422


async def test_a_row_names_the_budget_in_force_and_the_month_it_was_set_for(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    made = await budget(ada, ledger, food, "2026-11", 10000, carry=True)
    later = await row(ada, ledger, "2027-01", "Food")
    assert later["budget_id"] == made["id"]
    assert later["carry_over"] is True
    assert later["from"] == "2026-11"
    before = await row(ada, ledger, "2026-10", "Food")
    assert before["budget_id"] is None
    assert before["carry_over"] is None
    assert before["from"] is None
    await ada.delete(f"/api/budgets/{made['id']}")
    removed = await row(ada, ledger, "2027-01", "Food")
    assert removed["budget_id"] is None
    assert removed["from"] is None

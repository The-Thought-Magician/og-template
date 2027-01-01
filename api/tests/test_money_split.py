"""Shared costs: how an entry is split, that the parts always add up to it, who may be in a split,
and what happens to the split when the entry changes."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient
from sqlalchemy import select, update
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import MoneyEntry, MoneyShare
from app.money.shares import Split, amounts_of


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


def split_of(mode: str, *people: tuple[UUID, int | None]) -> Split:
    return Split.model_validate(
        {"mode": mode, "people": [{"user": str(user), "value": value} for user, value in people]}
    )


def ids(count: int) -> list[UUID]:
    return [uuid4() for _ in range(count)]


def test_equal_parts_give_the_left_over_units_to_the_first_people() -> None:
    first, second, third = ids(3)
    shares = amounts_of(100, split_of("equal", (first, None), (second, None), (third, None)))
    assert shares == [(first, 34), (second, 33), (third, 33)]


def test_parts_are_in_proportion_and_add_up_to_the_amount() -> None:
    first, second, third = ids(3)
    shares = amounts_of(1000, split_of("parts", (first, 1), (second, 2), (third, 2)))
    assert shares == [(first, 200), (second, 400), (third, 400)]
    odd = amounts_of(10, split_of("parts", (first, 1), (second, 1), (third, 1)))
    assert sum(part for _, part in odd) == 10
    assert [part for _, part in odd] == [4, 3, 3]


def test_an_exact_split_is_kept_as_sent_and_must_add_up() -> None:
    first, second = ids(2)
    assert amounts_of(500, split_of("exact", (first, 200), (second, 300))) == [
        (first, 200),
        (second, 300),
    ]
    with pytest.raises(HTTPException) as mismatch:
        amounts_of(500, split_of("exact", (first, 200), (second, 200)))
    assert mismatch.value.detail == "The shares must add up to the amount."


@pytest.mark.parametrize(
    ("mode", "people", "detail"),
    [
        ("exact", [(None, 100), (None, None)], "Give each person an amount"),
        ("parts", [(None, 0), (None, 2)], "at least one part"),
        ("parts", [(None, None)], "at least one part"),
    ],
)
def test_a_split_needs_a_value_for_each_person_where_the_mode_takes_one(
    mode: str, people: list[tuple[None, int | None]], detail: str
) -> None:
    listed = [(uuid4(), value) for _, value in people]
    with pytest.raises(HTTPException) as refused:
        amounts_of(200, split_of(mode, *listed))
    assert detail in str(refused.value.detail)


def test_a_person_is_listed_once_in_a_split() -> None:
    (user,) = ids(1)
    with pytest.raises(HTTPException) as twice:
        amounts_of(100, split_of("equal", (user, None), (user, None)))
    assert twice.value.detail == "Each person is listed once in a split."


def test_a_split_needs_people_and_a_known_mode() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Split.model_validate({"mode": "equal", "people": []})
    with pytest.raises(ValidationError):
        Split.model_validate({"mode": "random", "people": [{"user": str(uuid4())}]})


async def test_an_entry_split_between_members_keeps_its_shares(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    me = (await ada.get("/api/auth/me")).json()["id"]
    partner = (await bob.get("/api/auth/me")).json()["id"]
    body = {
        "kind": "spending",
        "amount": 1000,
        "day": "2027-01-05",
        "category": food,
        "what": "Dinner",
        "paid_by": me,
        "split": {"mode": "equal", "people": [{"user": me}, {"user": partner}]},
    }
    made = await ada.post(f"/api/ledgers/{ledger}/entries", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["shares"] == [
        {"user_id": me, "amount": 500},
        {"user_id": partner, "amount": 500},
    ]
    listed = (await ada.get(f"/api/ledgers/{ledger}/entries")).json()
    assert listed["entries"][0]["shares"] == made.json()["shares"]
    bob_entry = await bob.get(f"/api/ledgers/{ledger}/entries")
    assert bob_entry.status_code == 200


async def test_a_split_person_must_be_a_member(join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    outsider = (await ada.get("/api/auth/me")).json()["id"]
    body: dict[str, object] = {
        "kind": "spending",
        "amount": 1000,
        "day": "2027-01-05",
        "category": food,
        "what": "Dinner",
        "paid_by": outsider,
        "split": {"mode": "equal", "people": [{"user": outsider}, {"user": str(uuid4())}]},
    }
    response = await ada.post(f"/api/ledgers/{ledger}/entries", json=body)
    assert response.status_code == 422
    assert "not in the team" in response.json()["detail"]


async def test_a_changed_amount_needs_its_split_sent_again(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    me = (await ada.get("/api/auth/me")).json()["id"]
    made = await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 1000,
            "day": "2027-01-05",
            "category": food,
            "what": "Dinner",
            "paid_by": me,
            "split": {"mode": "parts", "people": [{"user": me, "value": 1}]},
        },
    )
    entry = made.json()["id"]
    refused = await ada.post(f"/api/entries/{entry}", json={"amount": 2000})
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Send the split again when the amount changes."
    again = await ada.post(
        f"/api/entries/{entry}",
        json={"amount": 2000, "split": {"mode": "equal", "people": [{"user": me}]}},
    )
    assert again.json()["shares"] == [{"user_id": me, "amount": 2000}]
    noted = await ada.post(f"/api/entries/{entry}", json={"note": "x"})
    assert noted.json()["shares"] == [{"user_id": me, "amount": 2000}]
    cleared = await ada.post(f"/api/entries/{entry}", json={"split": None})
    assert cleared.json()["shares"] == []
    assert await _share_count(app, entry) == 0
    free = await ada.post(f"/api/entries/{entry}", json={"amount": 3000})
    assert free.status_code == 200


async def test_a_split_that_does_not_add_up_is_refused_on_the_entry(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    me = (await ada.get("/api/auth/me")).json()["id"]
    response = await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 1000,
            "day": "2027-01-05",
            "category": food,
            "what": "Dinner",
            "paid_by": me,
            "split": {"mode": "exact", "people": [{"user": me, "value": 900}]},
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "The shares must add up to the amount."


async def _share_count(app: FastAPI, entry: str) -> int:
    async with app.state.sessions() as session:
        return len(
            list(
                await session.scalars(select(MoneyShare).where(MoneyShare.entry_id == UUID(entry)))
            )
        )


async def flat(app: FastAPI, join: Join) -> tuple[AsyncClient, AsyncClient, str, str, str]:
    """Ada (an owner) and Bob (a member) in one ledger. Returns their clients, the ledger, the Food
    category and Ada's id."""
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    me = (await ada.get("/api/auth/me")).json()["id"]
    return ada, bob, ledger, food, me


def dinner(food: str, me: str, **extra: object) -> dict[str, object]:
    return {
        "kind": "spending",
        "amount": 1000,
        "day": "2027-01-05",
        "category": food,
        "what": "Dinner",
        "paid_by": me,
        "split": {"mode": "equal", "people": [{"user": me}]},
        **extra,
    }


async def test_only_spending_can_be_split(app: FastAPI, join: Join) -> None:
    ada, _, ledger, food, me = await flat(app, join)
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    pay = next(item["id"] for item in categories if item["title"] == "Income")
    income = dinner(pay, me, kind="income")
    refused = await ada.post(f"/api/ledgers/{ledger}/entries", json=income)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Only a spending can be split."
    split = (await ada.post(f"/api/ledgers/{ledger}/entries", json=dinner(food, me))).json()
    by_kind = await ada.post(
        f"/api/entries/{split['id']}", json={"kind": "income", "category": pay}
    )
    assert by_kind.status_code == 422
    assert by_kind.json()["detail"] == "Only a spending can be split."
    assert (await ada.get(f"/api/ledgers/{ledger}/entries")).json()["entries"][0]["kind"] == (
        "spending"
    )


async def test_a_split_says_who_paid(app: FastAPI, join: Join) -> None:
    ada, _, ledger, food, me = await flat(app, join)
    no_payer = dinner(food, me, paid_by=None)
    refused = await ada.post(f"/api/ledgers/{ledger}/entries", json=no_payer)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Say who paid."
    split = (await ada.post(f"/api/ledgers/{ledger}/entries", json=dinner(food, me))).json()
    cleared = await ada.post(f"/api/entries/{split['id']}", json={"paid_by": None})
    assert cleared.status_code == 422
    assert cleared.json()["detail"] == "Say who paid."
    assert (await ada.get(f"/api/ledgers/{ledger}/entries")).json()["entries"][0]["paid_by"] == me


async def test_an_entry_that_is_waiting_approved_or_paid_cannot_be_split(
    app: FastAPI, join: Join
) -> None:
    ada, _, ledger, food, me = await flat(app, join)
    for state in ("waiting", "approved", "paid"):
        made = (
            await ada.post(
                f"/api/ledgers/{ledger}/entries", json={**dinner(food, me), "split": None}
            )
        ).json()
        async with app.state.sessions.begin() as session:
            await session.execute(
                update(MoneyEntry).where(MoneyEntry.id == made["id"]).values(state=state)
            )
        response = await ada.post(
            f"/api/entries/{made['id']}",
            json={"split": {"mode": "equal", "people": [{"user": me}]}},
        )
        assert response.status_code == 409, state
        assert "split" in response.json()["detail"].lower()

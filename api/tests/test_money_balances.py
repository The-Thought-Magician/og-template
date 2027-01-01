"""Balances of shared costs: who owes whom, the fewest payments that settle them, settling up,
and people who left the team."""

import random
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, update
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import TeamMember, User
from app.money.balances import LEFT, names_of, payments_for


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


def applied(nets: dict[Any, int], payments: list[tuple[Any, Any, int]]) -> dict[Any, int]:
    """The balances after each payment is made."""
    left = dict(nets)
    for payer, receiver, amount in payments:
        left[payer] += amount
        left[receiver] -= amount
    return left


def test_nothing_owed_means_no_payment() -> None:
    assert payments_for({"a": 0, "b": 0}) == []


def test_two_people_settle_with_one_payment() -> None:
    assert payments_for({"a": 10, "b": -10}) == [("b", "a", 10)]


def test_three_people_settle_with_two_payments() -> None:
    payments = payments_for({"a": 15, "b": -10, "c": -5})
    assert len(payments) == 2
    assert sorted(payments) == [("b", "a", 10), ("c", "a", 5)]


def test_the_fewest_payments_split_the_people_into_groups_that_add_up_to_nothing() -> None:
    assert len(payments_for({"a": 2, "b": 1, "c": -1, "d": -2})) == 2
    grouped = payments_for({"a": 5, "b": -5, "c": 3, "d": 2, "e": -5})
    assert len(grouped) == 3
    assert applied({"a": 5, "b": -5, "c": 3, "d": 2, "e": -5}, grouped) == {
        "a": 0,
        "b": 0,
        "c": 0,
        "d": 0,
        "e": 0,
    }


def test_the_fewest_payments_of_one_group_of_four_is_three() -> None:
    nets = {"a": 3, "b": 1, "c": -2, "d": -2}
    payments = payments_for(nets)
    assert len(payments) == 3
    assert applied(nets, payments) == {"a": 0, "b": 0, "c": 0, "d": 0}


def test_a_large_group_is_settled_and_every_balance_ends_at_nothing() -> None:
    generator = random.Random(7)
    nets: dict[str, int] = {}
    for index in range(20):
        nets[f"p{index}"] = generator.randint(-50, 50)
    nets["p20"] = -sum(nets.values())
    payments = payments_for(nets)
    assert len(payments) <= len(nets) - 1
    assert all(net == 0 for net in applied(nets, payments).values())


def test_fourteen_people_use_the_greedy_settling_and_end_at_nothing() -> None:
    nets = {f"p{index}": (1 if index % 2 == 0 else -1) for index in range(14)}
    payments = payments_for(nets)
    assert all(net == 0 for net in applied(nets, payments).values())


async def ledger_with_dinner(
    app: FastAPI, join: Join
) -> tuple[AsyncClient, AsyncClient, AsyncClient, str, str, dict[str, str]]:
    """Ada pays 900.00 for a dinner shared equally by Ada, Bob and Carol."""
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await add(app, team, "carol", "member")
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    people = {
        name: (await client.get("/api/auth/me")).json()["id"]
        for name, client in (("ada", ada), ("bob", bob), ("carol", carol))
    }
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 90000,
            "day": "2027-01-05",
            "category": food,
            "what": "Dinner",
            "paid_by": people["ada"],
            "split": {
                "mode": "equal",
                "people": [{"user": people[name]} for name in ("ada", "bob", "carol")],
            },
        },
    )
    return ada, bob, carol, team, ledger, people


async def test_balances_show_who_is_owed_and_the_payments_that_settle_it(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, _, ledger, people = await ledger_with_dinner(app, join)
    shown = (await ada.get(f"/api/ledgers/{ledger}/balances")).json()
    nets = {person["user_id"]: person["net"] for person in shown["people"]}
    assert nets == {
        people["ada"]: 60000,
        people["bob"]: -30000,
        people["carol"]: -30000,
    }
    assert sorted((p["from_user"], p["to_user"], p["amount"]) for p in shown["payments"]) == sorted(
        [
            (people["bob"], people["ada"], 30000),
            (people["carol"], people["ada"], 30000),
        ]
    )
    assert shown["payments"][0]["to_name"] == "Team member"


async def test_a_settlement_is_a_payment_between_two_members(app: FastAPI, join: Join) -> None:
    ada, bob, _, _, ledger, people = await ledger_with_dinner(app, join)
    settled = await bob.post(
        f"/api/ledgers/{ledger}/settle",
        json={
            "from_user": people["bob"],
            "to_user": people["ada"],
            "amount": 30000,
            "day": "2027-01-06",
        },
    )
    assert settled.status_code == 201, settled.text
    assert settled.json()["amount"] == 30000
    shown = (await ada.get(f"/api/ledgers/{ledger}/balances")).json()
    assert [p["user_id"] for p in shown["people"]] == [people["ada"], people["carol"]]
    assert [(p["from_user"], p["amount"]) for p in shown["payments"]] == [(people["carol"], 30000)]
    assert (await ada.get(f"/api/ledgers/{ledger}")).json()["has_entries"] is True


async def test_a_settlement_is_refused_for_the_same_person_or_an_outsider(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, _, ledger, people = await ledger_with_dinner(app, join)
    url = f"/api/ledgers/{ledger}/settle"
    same = await ada.post(
        url,
        json={
            "from_user": people["bob"],
            "to_user": people["bob"],
            "amount": 5,
            "day": "2027-01-06",
        },
    )
    assert same.status_code == 422
    assert same.json()["detail"] == "Pick two different people."
    outsider = await ada.post(
        url,
        json={
            "from_user": people["bob"],
            "to_user": str(uuid4()),
            "amount": 5,
            "day": "2027-01-06",
        },
    )
    assert outsider.status_code == 422
    zero = await ada.post(
        url,
        json={
            "from_user": people["bob"],
            "to_user": people["ada"],
            "amount": 0,
            "day": "2027-01-06",
        },
    )
    assert zero.status_code == 422


async def test_a_viewer_reads_balances_and_cannot_settle(app: FastAPI, join: Join) -> None:
    _, bob, _, team, ledger, people = await ledger_with_dinner(app, join)
    viewer = await join("frank")
    await add(app, team, "frank", "viewer")
    assert (await viewer.get(f"/api/ledgers/{ledger}/balances")).status_code == 200
    refused = await viewer.post(
        f"/api/ledgers/{ledger}/settle",
        json={
            "from_user": people["bob"],
            "to_user": people["ada"],
            "amount": 5,
            "day": "2027-01-06",
        },
    )
    assert refused.status_code == 403


async def test_an_archived_ledger_takes_no_settlement(app: FastAPI, join: Join) -> None:
    ada, bob, _, _, ledger, people = await ledger_with_dinner(app, join)
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    response = await bob.post(
        f"/api/ledgers/{ledger}/settle",
        json={
            "from_user": people["bob"],
            "to_user": people["ada"],
            "amount": 5,
            "day": "2027-01-06",
        },
    )
    assert response.status_code == 409


async def test_a_person_who_left_keeps_their_lines_under_someone_who_left(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, team, ledger, people = await ledger_with_dinner(app, join)
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(people["bob"])))
    shown = (await ada.get(f"/api/ledgers/{ledger}/balances")).json()
    left = [p for p in shown["people"] if p["user_id"] is None]
    assert [(p["name"], p["net"]) for p in left] == [(LEFT, -30000)]
    assert LEFT in [p["from_name"] for p in shown["payments"]]


async def test_a_payment_by_someone_who_left_is_shown_as_theirs(app: FastAPI, join: Join) -> None:
    """A split needs its payer, so the dinner is paid by Bob, who then leaves the team."""
    ada, _, _, _, ledger, people = await ledger_with_dinner(app, join)
    entry = (await ada.get(f"/api/ledgers/{ledger}/entries")).json()["entries"][0]
    await ada.post(f"/api/entries/{entry['id']}", json={"paid_by": people["bob"]})
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(people["bob"])))
    shown = (await ada.get(f"/api/ledgers/{ledger}/balances")).json()
    assert [p["net"] for p in shown["people"] if p["name"] == LEFT] == [60000]
    assert sum(p["net"] for p in shown["people"]) == 0


async def test_an_entry_paid_by_nobody_owes_nothing_if_it_is_not_split(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = (
        await ada.post(f"/api/teams/{team}/ledgers", json={"title": "Own", "currency": "INR"})
    ).json()["id"]
    categories = (await ada.get(f"/api/ledgers/{ledger}")).json()["categories"]
    food = next(item["id"] for item in categories if item["title"] == "Food")
    await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 500,
            "day": "2027-01-05",
            "category": food,
            "what": "x",
        },
    )
    shown: dict[str, Any] = (await ada.get(f"/api/ledgers/{ledger}/balances")).json()
    assert shown == {"people": [], "payments": []}


async def test_nobody_has_no_name_to_look_up(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        assert await names_of(session, set()) == {}


async def settle_up(client: AsyncClient, ledger: str, payer: str, receiver: str, day: str) -> str:
    response = await client.post(
        f"/api/ledgers/{ledger}/settle",
        json={"from_user": payer, "to_user": receiver, "amount": 10000, "day": day},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def test_settlements_are_listed_newest_first_with_names(app: FastAPI, join: Join) -> None:
    ada, bob, _, _, ledger, people = await ledger_with_dinner(app, join)
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).where(User.id == UUID(people["bob"])).values(name="Bob"))
    older = await settle_up(bob, ledger, people["bob"], people["ada"], "2027-01-06")
    newer = await settle_up(bob, ledger, people["bob"], people["ada"], "2027-01-07")
    listed = (await ada.get(f"/api/ledgers/{ledger}/settlements")).json()
    assert [item["id"] for item in listed] == [newer, older]
    assert listed[0]["from_name"] == "Bob"
    assert listed[0]["to_user"] == people["ada"]
    assert listed[0]["made_by"] == people["bob"]
    assert (await ada.get(f"/api/ledgers/{ledger}/settlements")).status_code == 200


async def test_a_payment_of_someone_who_left_is_listed_under_someone_who_left(
    app: FastAPI, join: Join
) -> None:
    ada, bob, _, team, ledger, people = await ledger_with_dinner(app, join)
    await settle_up(bob, ledger, people["bob"], people["ada"], "2027-01-06")
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(people["bob"])))
    listed = (await ada.get(f"/api/ledgers/{ledger}/settlements")).json()
    assert [(item["from_name"], item["to_name"]) for item in listed] == [(LEFT, "Team member")]


async def test_a_settlement_is_removed_by_its_maker_or_an_owner_only(
    app: FastAPI, join: Join
) -> None:
    ada, bob, carol, _, ledger, people = await ledger_with_dinner(app, join)
    by_bob = await settle_up(bob, ledger, people["bob"], people["ada"], "2027-01-06")
    by_ada = await settle_up(ada, ledger, people["carol"], people["ada"], "2027-01-06")
    assert (await carol.delete(f"/api/settlements/{by_bob}")).status_code == 403
    assert (await ada.delete(f"/api/settlements/{by_bob}")).status_code == 204
    assert (await bob.delete(f"/api/settlements/{by_ada}")).status_code == 403
    assert (await bob.delete(f"/api/settlements/{by_ada}")).status_code == 403
    assert (await bob.delete(f"/api/settlements/{by_bob}")).status_code == 404
    assert [
        item["id"] for item in (await ada.get(f"/api/ledgers/{ledger}/settlements")).json()
    ] == [by_ada]
    assert (await bob.delete(f"/api/settlements/{uuid4()}")).status_code == 404


async def test_a_settlement_is_not_removed_from_an_archived_ledger(
    app: FastAPI, join: Join
) -> None:
    ada, bob, _, _, ledger, people = await ledger_with_dinner(app, join)
    made = await settle_up(bob, ledger, people["bob"], people["ada"], "2027-01-06")
    assert (await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})).status_code == 200
    assert (await bob.delete(f"/api/settlements/{made}")).status_code == 409

"""Claims: "Pay me back" by the person who paid, and the owner's approve, refuse and paid steps,
including that nobody approves their own claim unless they are the only owner."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import MoneyEntry, TeamMember, User


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Flat", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, str]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: item["id"] for item in shown["categories"]}


async def user_of(client: AsyncClient) -> str:
    return str((await client.get("/api/auth/me")).json()["id"])


async def paid_by(
    client: AsyncClient, ledger: str, payer: str, kind: str = "spending"
) -> dict[str, Any]:
    categories = await categories_of(client, ledger)
    category = categories["Food"] if kind == "spending" else categories["Income"]
    response = await client.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": kind,
            "amount": 2500,
            "day": "2027-01-05",
            "category": category,
            "what": "Taxi",
            "paid_by": payer,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def set_state(app: FastAPI, entry: str, state: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MoneyEntry).where(MoneyEntry.id == UUID(entry)).values(state=state)
        )


async def make_owner(app: FastAPI, team: str, name: str) -> None:
    async with app.state.sessions.begin() as session:
        user = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
        member = await session.get(TeamMember, (UUID(team), user))
        assert member is not None
        member.role = "owner"


async def test_the_person_who_paid_asks_to_be_paid_back(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    ada_id = await user_of(ada)
    entry = await paid_by(ada, ledger, ada_id)
    refused = await bob.post(f"/api/entries/{entry['id']}/claim")
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Only the person who paid can ask to be paid back."
    claimed = await ada.post(f"/api/entries/{entry['id']}/claim")
    assert claimed.status_code == 200
    assert claimed.json()["state"] == "waiting"
    assert claimed.json()["claimed_by"] == ada_id
    assert claimed.json()["claim_reason"] is None
    again = await ada.post(f"/api/entries/{entry['id']}/claim")
    assert again.status_code == 409


async def test_the_maker_of_an_entry_with_nobody_paying_may_ask(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    made = await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 100,
            "day": "2027-01-05",
            "category": food,
            "what": "x",
        },
    )
    claimed = await ada.post(f"/api/entries/{made.json()['id']}/claim")
    assert claimed.status_code == 200


async def test_only_spending_can_be_paid_back(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    income = await paid_by(ada, ledger, await user_of(ada), kind="income")
    response = await ada.post(f"/api/entries/{income['id']}/claim")
    assert response.status_code == 422
    assert response.json()["detail"] == "Only a spending can be paid back."


async def test_a_refused_claim_can_be_asked_again(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    entry = await paid_by(ada, ledger, await user_of(ada))
    await ada.post(f"/api/entries/{entry['id']}/claim")
    await set_state(app, entry["id"], "refused")
    again = await ada.post(f"/api/entries/{entry['id']}/claim")
    assert again.status_code == 200
    assert again.json()["state"] == "waiting"


async def test_an_owner_approves_and_then_marks_paid(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "owner")
    entry = await paid_by(bob, ledger, await user_of(bob))
    await bob.post(f"/api/entries/{entry['id']}/claim")
    approved = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    assert approved.status_code == 200
    assert approved.json()["state"] == "approved"
    paid = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "paid"})
    assert paid.json()["state"] == "paid"
    again = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "paid"})
    assert again.status_code == 409


async def test_an_owner_refuses_with_a_reason(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "owner")
    entry = await paid_by(bob, ledger, await user_of(bob))
    await bob.post(f"/api/entries/{entry['id']}/claim")
    no_reason = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "refuse"})
    assert no_reason.status_code == 422
    blank = await ada.post(
        f"/api/entries/{entry['id']}/decide", json={"decision": "refuse", "reason": "  "}
    )
    assert blank.status_code == 422
    refused = await ada.post(
        f"/api/entries/{entry['id']}/decide",
        json={"decision": "refuse", "reason": "Not for the flat."},
    )
    assert refused.json()["state"] == "refused"
    assert refused.json()["claim_reason"] == "Not for the flat."
    again = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    assert again.status_code == 409


async def test_only_a_waiting_claim_is_approved_or_refused_and_only_an_approved_one_is_paid(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    entry = await paid_by(ada, ledger, await user_of(ada))
    not_waiting = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    assert not_waiting.status_code == 409
    assert not_waiting.json()["detail"] == "Only a waiting claim can be approved or refused."
    not_approved = await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "paid"})
    assert not_approved.status_code == 409
    assert not_approved.json()["detail"] == "Only an approved claim can be marked paid."


async def test_nobody_approves_their_own_claim_unless_they_are_the_only_owner(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "owner")
    mine = await paid_by(ada, ledger, await user_of(ada))
    await ada.post(f"/api/entries/{mine['id']}/claim")
    refused = await ada.post(f"/api/entries/{mine['id']}/decide", json={"decision": "approve"})
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Another owner must approve a claim of your own."
    approved = await bob.post(f"/api/entries/{mine['id']}/decide", json={"decision": "approve"})
    assert approved.json()["state"] == "approved"
    solo = await join("solo")
    solo_team = await make_team(solo)
    solo_ledger = await ledger_of(solo, solo_team)
    own = await paid_by(solo, solo_ledger, await user_of(solo))
    await solo.post(f"/api/entries/{own['id']}/claim")
    alone = await solo.post(f"/api/entries/{own['id']}/decide", json={"decision": "approve"})
    assert alone.json()["state"] == "approved"


async def test_members_decide_nothing_and_outsiders_see_nothing(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    entry = await paid_by(ada, ledger, await user_of(ada))
    await ada.post(f"/api/entries/{entry['id']}/claim")
    member = await bob.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    assert member.status_code == 403
    outsider = await carol.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    assert outsider.status_code == 404
    assert (await carol.post(f"/api/entries/{entry['id']}/claim")).status_code == 404


async def test_an_archived_ledger_takes_no_claim_or_decision(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    entry = await paid_by(ada, ledger, await user_of(ada))
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await ada.post(f"/api/entries/{entry['id']}/claim")).status_code == 409
    assert (
        await ada.post(f"/api/entries/{entry['id']}/decide", json={"decision": "approve"})
    ).status_code == 409


async def test_the_list_filters_by_state(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    entry = await paid_by(ada, ledger, await user_of(ada))
    await paid_by(ada, ledger, await user_of(ada))
    await ada.post(f"/api/entries/{entry['id']}/claim")
    waiting = await ada.get(f"/api/ledgers/{ledger}/entries", params={"state": "waiting"})
    assert [row["id"] for row in waiting.json()["entries"]] == [entry["id"]]
    assert waiting.json()["count"] == 1
    assert (
        await ada.get(f"/api/ledgers/{ledger}/entries", params={"state": "bogus"})
    ).status_code == 422


async def test_an_entry_that_is_split_cannot_be_claimed(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = (await categories_of(ada, ledger))["Food"]
    me = await user_of(ada)
    made_entry = await ada.post(
        f"/api/ledgers/{ledger}/entries",
        json={
            "kind": "spending",
            "amount": 1000,
            "day": "2027-01-05",
            "category": food,
            "what": "Dinner",
            "paid_by": me,
            "split": {"mode": "equal", "people": [{"user": me}]},
        },
    )
    assert made_entry.status_code == 201, made_entry.text
    response = await ada.post(f"/api/entries/{made_entry.json()['id']}/claim")
    assert response.status_code == 409
    assert response.json()["detail"] == "A split entry is already shared, so it cannot be claimed."

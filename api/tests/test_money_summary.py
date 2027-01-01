"""Totals for charts and the CSV export: the same filter as the list, names for people who are in or
have left the team, and text that starts like a formula is written safely."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import TeamMember
from app.money import summary


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Home: May", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, str]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: item["id"] for item in shown["categories"]}


async def me_of(client: AsyncClient) -> str:
    return str((await client.get("/api/auth/me")).json()["id"])


async def entry(client: AsyncClient, ledger: str, **extra: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "spending",
        "amount": 1000,
        "day": "2027-01-05",
        "what": "Tea",
        **extra,
    }
    response = await client.post(f"/api/ledgers/{ledger}/entries", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def test_the_summary_totals_by_month_category_and_person(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    ada_id, bob_id = await me_of(ada), await me_of(bob)
    await entry(
        ada, ledger, category=categories["Food"], amount=1000, day="2027-01-05", paid_by=ada_id
    )
    await entry(
        ada, ledger, category=categories["Food"], amount=500, day="2027-02-01", paid_by=bob_id
    )
    await entry(ada, ledger, category=categories["Transport"], amount=300, day="2027-02-03")
    await entry(
        ada, ledger, kind="income", category=categories["Income"], amount=9000, day="2027-02-10"
    )
    shown = (await ada.get(f"/api/ledgers/{ledger}/summary")).json()
    assert shown["by_month"] == [
        {"month": "2027-01", "income": 0, "spending": 1000},
        {"month": "2027-02", "income": 9000, "spending": 800},
    ]
    assert shown["by_category"] == [
        {
            "category_id": categories["Income"],
            "title": "Income",
            "colour": "yellow",
            "kind": "income",
            "total": 9000,
        },
        {
            "category_id": categories["Food"],
            "title": "Food",
            "colour": "orange",
            "kind": "spending",
            "total": 1500,
        },
        {
            "category_id": categories["Transport"],
            "title": "Transport",
            "colour": "green",
            "kind": "spending",
            "total": 300,
        },
    ]
    by_person = {row["name"]: row for row in shown["by_person"]}
    assert by_person["Team member"]["user_id"] in (ada_id, bob_id)
    assert by_person["Not recorded"] == {
        "user_id": None,
        "name": "Not recorded",
        "income": 9000,
        "spending": 300,
    }
    assert sum(row["spending"] for row in shown["by_person"]) == 1800


async def test_the_summary_counts_over_the_same_filter_as_the_list(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await entry(ada, ledger, category=categories["Food"], day="2027-01-05", what="Bread")
    await entry(ada, ledger, category=categories["Transport"], day="2027-02-05", what="Bus")
    await entry(ada, ledger, category=categories["Food"], day="2027-03-05", what="Bread 2")
    url = f"/api/ledgers/{ledger}/summary"
    window = (await ada.get(url, params={"from": "2027-02", "to": "2027-02"})).json()
    assert [row["month"] for row in window["by_month"]] == ["2027-02"]
    only_food = (await ada.get(url, params={"category": categories["Food"]})).json()
    assert [row["month"] for row in only_food["by_month"]] == ["2027-01", "2027-03"]
    bread = (await ada.get(url, params={"text": "bread"})).json()
    assert sum(row["spending"] for row in bread["by_month"]) == 2000
    income = (await ada.get(url, params={"kind": "income"})).json()
    assert income == {"by_month": [], "by_category": [], "by_person": []}
    waiting = (await ada.get(url, params={"state": "waiting"})).json()
    assert waiting["by_month"] == []
    assert (await ada.get(url, params={"from": "2027-03", "to": "2027-01"})).status_code == 422
    assert (await ada.get(url, params={"from": "2027-13"})).status_code == 422


async def test_a_left_person_is_shown_as_someone_who_left(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await entry(bob, ledger, category=categories["Food"], paid_by=await me_of(bob), amount=400)
    async with app.state.sessions.begin() as session:
        await session.execute(
            delete(TeamMember).where(TeamMember.user_id == UUID(await me_of(bob)))
        )
    shown = (await ada.get(f"/api/ledgers/{ledger}/summary")).json()
    assert [(row["name"], row["user_id"], row["spending"]) for row in shown["by_person"]] == [
        ("Someone who left", None, 400)
    ]


async def test_the_summary_is_for_viewers_and_unknown_to_outsiders(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    assert (await bob.get(f"/api/ledgers/{ledger}/summary")).status_code == 200
    assert (await carol.get(f"/api/ledgers/{ledger}/summary")).status_code == 404
    assert (await carol.post(f"/api/ledgers/{ledger}/export", json={})).status_code == 404


async def test_the_export_is_csv_with_a_byte_order_mark_and_safe_text(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await entry(
        ada,
        ledger,
        category=categories["Food"],
        amount=45050,
        day="2027-01-05",
        what='=HYPERLINK("x")',
        note="a, b",
        paid_by=await me_of(ada),
    )
    response = await ada.post(f"/api/ledgers/{ledger}/export", json={})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == (
        "attachment; filename=\"Home_ May.csv\"; filename*=UTF-8''Home_%20May.csv"
    )
    assert response.content.startswith(b"\xef\xbb\xbf")
    lines = response.content[3:].decode().split("\r\n")
    assert lines[0] == "Day,Kind,Category,What,Note,Amount,Paid by,Made by,State"
    assert (
        lines[1]
        == '2027-01-05,spending,Food,"\'=HYPERLINK(""x"")","a, b",450.50,Team member,Team member,ok'
    )


async def test_the_export_follows_the_filter_and_the_limit(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await entry(ada, ledger, category=categories["Food"], day="2027-01-05", what="Jan")
    await entry(ada, ledger, category=categories["Food"], day="2027-02-05", what="Feb")
    await entry(ada, ledger, category=categories["Transport"], day="2027-02-06", what="Bus")
    february = await ada.post(
        f"/api/ledgers/{ledger}/export",
        json={"from": "2027-02", "to": "2027-02", "category": categories["Food"]},
    )
    assert [
        line.split(",")[3] for line in february.content[3:].decode().split("\r\n")[1:] if line
    ] == ["Feb"]
    monkeypatch.setattr(summary, "MAX_ENTRIES", 2)
    capped = await ada.post(f"/api/ledgers/{ledger}/export", json={})
    assert len([line for line in capped.content[3:].decode().split("\r\n") if line]) == 3
    refused = await ada.post(
        f"/api/ledgers/{ledger}/export", json={"from": "2027-03", "to": "2027-01"}
    )
    assert refused.status_code == 422
    assert refused.json()["detail"] == "The last month comes on or after the first."


async def test_the_export_names_a_payer_who_left(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await entry(
        ada, ledger, category=categories["Food"], day="2027-01-05", paid_by=await me_of(bob)
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            delete(TeamMember).where(TeamMember.user_id == UUID(await me_of(bob)))
        )
    exported = await ada.post(f"/api/ledgers/{ledger}/export", json={})
    assert "Someone who left,Team member,ok" in exported.content.decode()


def test_the_payer_of_an_entry_is_shown_by_name_or_as_not_recorded_or_left() -> None:
    member = UUID(int=1)
    assert summary.person_of(None, set(), {}) == (None, "Not recorded")
    assert summary.person_of(member, {member}, {member: "Ada"}) == (member, "Ada")
    assert summary.person_of(UUID(int=2), {member}, {}) == (None, "Someone who left")

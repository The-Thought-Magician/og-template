"""Ledgers: making them with their categories, the free limit, reading, changing, archiving,
the currency lock, and who may delete one."""

from datetime import date
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from test_teams import Join, add, make_pro, make_team

from app.config import Settings
from app.models import MoneyCategory, MoneyEntry, MoneyLedger, TeamMember, User
from app.money.ledgers import DEFAULT_CATEGORIES


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


async def make_ledger(client: AsyncClient, team: str, title: str = "Home") -> Response:
    return await client.post(f"/api/teams/{team}/ledgers", json={"title": title, "currency": "INR"})


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await make_ledger(client, team)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def count(app: FastAPI, model: type, ledger: str | None = None) -> int:
    query = select(func.count()).select_from(model)
    if ledger is not None:
        query = query.where(model.ledger_id == UUID(ledger))
    async with app.state.sessions() as session:
        return await session.scalar(query) or 0


async def add_entry(app: FastAPI, ledger: str) -> None:
    async with app.state.sessions.begin() as session:
        category = await session.scalar(
            select(MoneyCategory.id).where(MoneyCategory.ledger_id == UUID(ledger)).limit(1)
        )
        session.add(
            MoneyEntry(
                ledger_id=UUID(ledger),
                kind="spending",
                amount=100,
                day=date(2027, 1, 1),
                category_id=category,
                what="Tea",
                source="hand",
            )
        )


async def set_role(app: FastAPI, team: str, name: str, role: str) -> None:
    async with app.state.sessions.begin() as session:
        user = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
        member = await session.get(TeamMember, (UUID(team), user))
        assert member is not None
        member.role = role


async def test_a_ledger_comes_with_its_default_categories(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await make_ledger(ada, team)
    assert response.status_code == 201
    made = response.json()
    assert made == {
        "id": made["id"],
        "title": "Home",
        "currency": "INR",
        "decimals": 2,
        "archived": False,
    }
    ledger = made["id"]
    async with app.state.sessions() as session:
        categories = (
            await session.scalars(
                select(MoneyCategory)
                .where(MoneyCategory.ledger_id == UUID(ledger))
                .order_by(MoneyCategory.position)
            )
        ).all()
    assert [(c.title, c.colour, c.kind) for c in categories] == DEFAULT_CATEGORIES


async def test_the_currency_sets_the_decimals(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post(
        f"/api/teams/{team}/ledgers", json={"title": "Trip", "currency": "JPY"}
    )
    assert response.status_code == 201
    assert response.json()["decimals"] == 0


@pytest.mark.parametrize(
    "body",
    [{"title": "", "currency": "INR"}, {"title": "Home", "currency": "inr"}, {"title": "Home"}],
)
async def test_a_ledger_needs_a_title_and_a_currency_code(join: Join, body: dict[str, str]) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post(f"/api/teams/{team}/ledgers", json=body)
    assert response.status_code == 422


async def test_a_free_team_holds_ten_ledgers_and_archived_ones_do_not_count(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledgers = [await ledger_of(ada, team) for _ in range(10)]
    refused = await make_ledger(ada, team)
    assert refused.status_code == 409
    assert "A free team holds 10 ledgers" in refused.json()["detail"]
    assert (
        await ada.post(f"/api/ledgers/{ledgers[0]}", json={"archived": True})
    ).status_code == 200
    assert (await make_ledger(ada, team)).status_code == 201


async def test_a_pro_team_has_no_ledger_limit(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await make_pro(app, "ada")
    team = await make_team(ada)
    for _ in range(11):
        assert (await make_ledger(ada, team)).status_code == 201


async def test_restoring_a_ledger_in_a_full_free_team_is_refused(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await ledger_of(ada, team)
    assert (await ada.post(f"/api/ledgers/{first}", json={"archived": True})).status_code == 200
    for _ in range(10):
        await ledger_of(ada, team)
    response = await ada.post(f"/api/ledgers/{first}", json={"archived": False})
    assert response.status_code == 409


async def test_restoring_a_ledger_with_room_works(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await ledger_of(ada, team)
    await ada.post(f"/api/ledgers/{first}", json={"archived": True})
    response = await ada.post(f"/api/ledgers/{first}", json={"archived": False})
    assert response.status_code == 200
    assert response.json()["archived"] is False


async def test_viewers_read_and_outsiders_are_told_nothing(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    listed = await bob.get(f"/api/teams/{team}/ledgers")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [ledger]
    assert (await bob.get(f"/api/ledgers/{ledger}")).status_code == 200
    assert (await bob.post(f"/api/ledgers/{ledger}", json={"title": "Mine"})).status_code == 403
    carol = await join("carol")
    assert (await carol.get(f"/api/ledgers/{ledger}")).status_code == 404
    assert (await carol.get(f"/api/teams/{team}/ledgers")).status_code == 404
    assert (await make_ledger(carol, team)).status_code == 404


async def test_a_member_renames_and_changes_the_currency_of_an_empty_ledger(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    renamed = await bob.post(f"/api/ledgers/{ledger}", json={"title": "Flat", "currency": "USD"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Flat"
    assert renamed.json()["decimals"] == 2
    assert renamed.json()["has_entries"] is False


async def test_the_currency_is_fixed_once_there_are_entries(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add_entry(app, ledger)
    response = await ada.post(f"/api/ledgers/{ledger}", json={"currency": "USD"})
    assert response.status_code == 409
    assert "cannot change" in response.json()["detail"]
    same = await ada.post(f"/api/ledgers/{ledger}", json={"currency": "INR"})
    assert same.status_code == 200
    assert same.json()["has_entries"] is True


async def test_an_archived_ledger_is_read_only_until_restored(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    archived = await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert archived.json()["archived"] is True
    again = await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert again.status_code == 200
    renamed = await ada.post(f"/api/ledgers/{ledger}", json={"title": "Old"})
    assert renamed.status_code == 409
    assert "Restore it first" in renamed.json()["detail"]
    both = await ada.post(f"/api/ledgers/{ledger}", json={"archived": False, "title": "Back"})
    assert both.status_code == 200
    assert both.json()["title"] == "Back"
    assert (await ada.post(f"/api/ledgers/{ledger}", json={"archived": False})).status_code == 200


async def test_only_owners_delete_a_ledger_and_its_entries_go_with_it(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add_entry(app, ledger)
    await add(app, team, "bob", "member")
    assert (await bob.delete(f"/api/ledgers/{ledger}")).status_code == 403
    assert (await ada.delete(f"/api/ledgers/{ledger}")).status_code == 204
    assert (await ada.get(f"/api/ledgers/{ledger}")).status_code == 404
    assert await count(app, MoneyLedger) == 0
    assert await count(app, MoneyCategory) == 0
    assert await count(app, MoneyEntry) == 0


async def test_a_member_turned_into_a_viewer_cannot_change_the_ledger(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    await set_role(app, team, "bob", "viewer")
    assert (await bob.post(f"/api/ledgers/{ledger}", json={"title": "x"})).status_code == 403
    assert (await bob.get(f"/api/ledgers/{ledger}")).status_code == 200
    assert await count(app, MoneyCategory, ledger) == len(DEFAULT_CATEGORIES)


async def test_a_ledger_names_its_team_and_the_readers_role(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    assert (await ada.get(f"/api/ledgers/{ledger}")).json()["role"] == "owner"
    shown = (await bob.get(f"/api/ledgers/{ledger}")).json()
    assert shown["team_id"] == team
    assert shown["role"] == "member"
    await set_role(app, team, "bob", "viewer")
    assert (await bob.get(f"/api/ledgers/{ledger}")).json()["role"] == "viewer"
    changed = await ada.post(f"/api/ledgers/{ledger}", json={"title": "Flat"})
    assert changed.json()["team_id"] == team
    assert changed.json()["role"] == "owner"

"""Categories: adding, renaming, colouring, archiving, moving, merging and deleting them, and who
may do each. A category in use is merged or archived, never lost."""

from datetime import date
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import MoneyCategory, MoneyEntry, MoneyRepeat
from app.money.categories import IN_USE, TAKEN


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


async def category(
    client: AsyncClient, ledger: str, title: str, kind: str = "spending"
) -> Response:
    body = {"title": title, "colour": "blue", "kind": kind}
    return await client.post(f"/api/ledgers/{ledger}/categories", json=body)


async def titles_of(client: AsyncClient, ledger: str) -> list[str]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return [item["title"] for item in shown["categories"]]


async def ids_by_title(app: FastAPI, ledger: str) -> dict[str, UUID]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(MoneyCategory).where(MoneyCategory.ledger_id == UUID(ledger))
        )
        return {row.title: row.id for row in found}


async def make_entry(app: FastAPI, ledger: str, category_id: UUID) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            MoneyEntry(
                ledger_id=UUID(ledger),
                kind="spending",
                amount=100,
                day=date(2027, 1, 1),
                category_id=category_id,
                what="Tea",
                source="hand",
            )
        )


async def make_rule(app: FastAPI, ledger: str, category_id: UUID) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            MoneyRepeat(
                ledger_id=UUID(ledger),
                every="month",
                from_day=date(2027, 1, 1),
                kind="spending",
                amount=100,
                category_id=category_id,
                what="Rent",
            )
        )


async def test_a_category_is_added_at_the_end_of_the_list(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    made = await category(ada, ledger, "Gifts")
    assert made.status_code == 201, made.text
    assert made.json()["archived"] is False
    assert made.json()["kind"] == "spending"
    assert (await titles_of(ada, ledger))[-1] == "Gifts"


async def test_a_category_name_is_unique_whatever_the_case_and_archived_ones_count(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    clash = await category(ada, ledger, "food")
    assert clash.status_code == 409
    assert clash.json()["detail"] == TAKEN
    ids = await ids_by_title(app, ledger)
    await ada.post(f"/api/categories/{ids['Food']}", json={"archived": True})
    assert (await category(ada, ledger, "FOOD")).status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"title": "Gifts", "colour": "teal", "kind": "spending"},
        {"title": "Gifts", "colour": "blue", "kind": "savings"},
        {"title": "", "colour": "blue", "kind": "spending"},
    ],
)
async def test_a_category_needs_a_known_colour_kind_and_title(
    join: Join, body: dict[str, str]
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    response = await ada.post(f"/api/ledgers/{ledger}/categories", json=body)
    assert response.status_code == 422


async def test_a_viewer_cannot_add_and_an_outsider_is_not_told_the_ledger(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    assert (await category(bob, ledger, "Gifts")).status_code == 403
    assert (await category(carol, ledger, "Gifts")).status_code == 404


async def test_an_archived_ledger_takes_no_category_changes(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await category(ada, ledger, "Gifts")).status_code == 409
    assert (
        await ada.post(f"/api/categories/{ids['Food']}", json={"title": "Eat"})
    ).status_code == 409
    assert (await ada.post(f"/api/categories/{ids['Food']}/place", json={})).status_code == 409
    assert (
        await ada.post(f"/api/categories/{ids['Food']}/merge", json={"into": str(ids["Home"])})
    ).status_code == 409
    assert (await ada.delete(f"/api/categories/{ids['Food']}")).status_code == 409


async def test_a_category_is_renamed_recoloured_and_archived_and_restored(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    food = str(ids["Food"])
    same_name = await ada.post(f"/api/categories/{food}", json={"title": "FOOD"})
    assert same_name.status_code == 200
    assert same_name.json()["title"] == "FOOD"
    clash = await ada.post(f"/api/categories/{food}", json={"title": "home"})
    assert clash.status_code == 409
    coloured = await ada.post(f"/api/categories/{food}", json={"colour": "green"})
    assert coloured.json()["colour"] == "green"
    archived = await ada.post(f"/api/categories/{food}", json={"archived": True})
    assert archived.json()["archived"] is True
    restored = await ada.post(f"/api/categories/{food}", json={"archived": False})
    assert restored.json()["archived"] is False
    untouched = await ada.post(f"/api/categories/{food}", json={})
    assert untouched.json()["title"] == "FOOD"
    missing = await ada.post(f"/api/categories/{ledger}", json={"title": "x"})
    assert missing.status_code == 404


async def test_a_category_moves_in_front_of_another_or_to_the_end(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    assert (
        await ada.post(f"/api/categories/{ids['Income']}/place", json={"before": str(ids["Food"])})
    ).status_code == 204
    assert (await titles_of(ada, ledger))[:2] == ["Income", "Food"]
    assert (await ada.post(f"/api/categories/{ids['Income']}/place", json={})).status_code == 204
    assert (await titles_of(ada, ledger))[-1] == "Income"
    refused = await ada.post(
        f"/api/categories/{ids['Food']}/place", json={"before": str(ids["Food"])}
    )
    assert refused.status_code == 422


async def test_a_category_is_merged_into_another_of_its_kind(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    await make_entry(app, ledger, ids["Food"])
    await make_rule(app, ledger, ids["Food"])
    merged = await ada.post(f"/api/categories/{ids['Food']}/merge", json={"into": str(ids["Home"])})
    assert merged.status_code == 204
    assert "Food" not in await titles_of(ada, ledger)
    async with app.state.sessions() as session:
        entries = await session.scalars(select(MoneyEntry.category_id))
        rules = await session.scalars(select(MoneyRepeat.category_id))
        assert set(entries) == {ids["Home"]}
        assert set(rules) == {ids["Home"]}


@pytest.mark.parametrize("target", ["self", "income", "archived", "other"])
async def test_a_merge_needs_another_open_category_of_the_same_kind(
    app: FastAPI, join: Join, target: str
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    other = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    other_ids = await ids_by_title(app, other)
    chosen = {
        "self": ids["Food"],
        "income": ids["Income"],
        "archived": ids["Home"],
        "other": other_ids["Home"],
    }[target]
    if target == "archived":
        await ada.post(f"/api/categories/{chosen}", json={"archived": True})
    response = await ada.post(f"/api/categories/{ids['Food']}/merge", json={"into": str(chosen)})
    assert response.status_code == 422


async def test_an_unused_category_is_deleted_and_a_used_one_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    await make_entry(app, ledger, ids["Food"])
    refused = await ada.delete(f"/api/categories/{ids['Food']}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == IN_USE
    assert (await ada.delete(f"/api/categories/{ids['Fun']}")).status_code == 204
    assert "Fun" not in await titles_of(ada, ledger)
    assert (await ada.delete(f"/api/categories/{ids['Fun']}")).status_code == 404


async def test_a_member_may_delete_and_a_viewer_may_not(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    await add(app, team, "bob", "viewer")
    assert (await bob.delete(f"/api/categories/{ids['Fun']}")).status_code == 403
    assert (
        await bob.post(f"/api/categories/{ids['Fun']}/merge", json={"into": str(ids["Home"])})
    ).status_code == 403
    assert (await bob.post(f"/api/categories/{ids['Fun']}/place", json={})).status_code == 403
    assert (await bob.post(f"/api/categories/{ids['Fun']}", json={"title": "x"})).status_code == 403


@pytest.mark.parametrize(
    "change",
    [
        {"title": "FOOD", "colour": "green", "archived": True},
        {"title": "Food", "colour": "blue", "archived": True},
        {"title": "Food", "archived": True},
    ],
)
async def test_an_archived_category_sent_back_unchanged_with_another_change_is_saved(
    app: FastAPI, join: Join, change: dict[str, object]
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    ids = await ids_by_title(app, ledger)
    food = str(ids["Food"])
    archived = await ada.post(f"/api/categories/{food}", json={"archived": True})
    assert archived.status_code == 200
    sent_back = await ada.post(f"/api/categories/{food}", json=change)
    assert sent_back.status_code == 200, sent_back.text
    assert sent_back.json()["archived"] is True
    assert sent_back.json()["title"] == change.get("title", "Food")


async def test_sending_an_archived_category_as_archived_keeps_when_it_was_archived(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    food = str((await ids_by_title(app, ledger))["Food"])
    await ada.post(f"/api/categories/{food}", json={"archived": True})
    async with app.state.sessions() as session:
        first = await session.scalar(
            select(MoneyCategory.archived_at).where(MoneyCategory.id == UUID(food))
        )
    await ada.post(f"/api/categories/{food}", json={"colour": "green", "archived": True})
    async with app.state.sessions() as session:
        again = await session.scalar(
            select(MoneyCategory.archived_at).where(MoneyCategory.id == UUID(food))
        )
    assert first is not None
    assert again == first

"""A CRM: its book with People, Companies and Deals, who may make and read it, and what it keeps."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from test_tables_books import column_named, shown
from test_teams import Join, add, make_team

from app.config import Settings
from app.crm import books as crm_books
from app.crm.currency import shown as currency_shown
from app.crm.guard import STAGE_KEPT
from app.crm.sample import CHANCES
from app.main import create_app

ROLE_KEYS = {
    "people",
    "companies",
    "deals",
    "people.name",
    "people.email",
    "people.phone",
    "people.company",
    "people.owner",
    "companies.name",
    "companies.site",
    "companies.owner",
    "deals.title",
    "deals.company",
    "deals.people",
    "deals.stage",
    "deals.value",
    "deals.close_day",
    "deals.owner",
    "deals.lost_because",
    "deals.won",
    "deals.lost",
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def make_crm(client: AsyncClient, team: str, currency: str = "USD") -> dict[str, Any]:
    response = await client.post(
        f"/api/teams/{team}/crm", json={"title": "Sales", "currency": currency}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def crm_with_roles(join: Join, app: FastAPI) -> tuple[AsyncClient, str, dict[str, Any]]:
    ada = await join("ada")
    team = await make_team(ada)
    return ada, team, await make_crm(ada, team)


def stage_choices(book: dict[str, Any]) -> list[dict[str, Any]]:
    tables = {found["title"]: found for found in book["tables"]}
    columns = {found["title"]: found for found in tables["Deals"]["columns"]}
    return list(columns["Stage"]["options"]["choices"])


async def column_of(app: FastAPI, crm: dict[str, Any], table: str, title: str) -> str:
    return await column_named(app, crm["roles"][table], title)


def currency_of(book: dict[str, Any], table: str, title: str) -> dict[str, Any]:
    tables = {found["title"]: found for found in book["tables"]}
    columns = {found["title"]: found for found in tables[table]["columns"]}
    return dict(columns[title]["options"])


async def test_a_member_makes_a_crm_with_three_tables_and_their_roles(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    assert crm["title"] == "Sales"
    assert crm["currency"] == "USD"
    assert crm["role"] == "owner"
    assert crm["team_id"] == team
    assert set(crm["roles"]) == ROLE_KEYS
    book = await shown(ada, crm["book_id"])
    ids = {choice["name"]: choice["id"] for choice in stage_choices(book)}
    assert crm["chances"] == {ids[name]: chance for name, chance in CHANCES.items()}
    assert crm["roles"]["deals.won"] == ids["Won"]
    assert crm["roles"]["deals.lost"] == ids["Lost"]
    assert crm["stale_days"] == 14
    book = await shown(ada, crm["book_id"])
    assert [found["title"] for found in book["tables"]] == ["People", "Companies", "Deals"]
    assert crm["roles"]["deals.stage"] == await column_of(app, crm, "deals", "Stage")
    assert crm["roles"]["companies.owner"] == await column_of(app, crm, "companies", "Owner")


async def test_the_name_is_the_first_column_of_every_table(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    first = {table["title"]: table["columns"][0]["title"] for table in book["tables"]}
    assert first == {"People": "Name", "Companies": "Name", "Deals": "Title"}


@pytest.mark.parametrize(
    ("who", "role", "status"),
    [("ada", "owner", 201), ("mia", "member", 201), ("vic", "viewer", 403), ("oli", None, 404)],
)
async def test_every_role_on_the_create_route(
    join: Join, app: FastAPI, who: str, role: str | None, status: int
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    caller = ada if who == "ada" else await join(who)
    if role is not None and who != "ada":
        await add(app, team, who, role)
    response = await caller.post(f"/api/teams/{team}/crm", json={"title": "S", "currency": "USD"})
    assert response.status_code == status


async def test_an_unknown_team_answers_404(join: Join) -> None:
    ada = await join("ada")
    response = await ada.post(f"/api/teams/{uuid4()}/crm", json={"title": "S", "currency": "USD"})
    assert response.status_code == 404


async def test_a_signed_out_visitor_is_refused(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as anon:
        response = await anon.post(
            f"/api/teams/{team}/crm", json={"title": "Sales", "currency": "USD"}
        )
    assert response.status_code == 401


@pytest.mark.parametrize("currency", ["usd", "US", "USDX", "U5D", ""])
async def test_a_currency_is_three_capital_letters(join: Join, currency: str) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post(
        f"/api/teams/{team}/crm", json={"title": "Sales", "currency": currency}
    )
    assert response.status_code == 422


def test_a_currency_sets_its_decimals_and_its_sign() -> None:
    assert currency_shown("JPY") == (0, "")
    assert currency_shown("KWD") == (3, "")
    assert currency_shown("USD") == (2, "$")
    assert currency_shown("XYZ") == (2, "")


@pytest.mark.parametrize(
    ("code", "options"),
    [
        ("JPY", {"decimals": 0, "sign": ""}),
        ("KWD", {"decimals": 3, "sign": ""}),
        ("INR", {"decimals": 2, "sign": "₹"}),
    ],
)
async def test_the_value_of_a_deal_shows_the_currency(
    join: Join, code: str, options: dict[str, Any]
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    crm = await make_crm(ada, team, code)
    book = await shown(ada, crm["book_id"])
    assert currency_of(book, "Deals", "Value") == options


async def test_a_team_holds_a_limited_number_of_crms(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crm_books, "BOOKS_PER_TEAM", 1)
    ada = await join("ada")
    team = await make_team(ada)
    await make_crm(ada, team)
    response = await ada.post(f"/api/teams/{team}/crm", json={"title": "More", "currency": "USD"})
    assert response.status_code == 409
    assert response.json() == {"detail": "A team holds 1 books."}


async def test_crms_are_listed_and_read_by_members_and_viewers_only(
    join: Join, app: FastAPI
) -> None:
    ada, team, first = await crm_with_roles(join, app)
    second = await make_crm(ada, team, "EUR")
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    listed = (await vic.get(f"/api/teams/{team}/crm")).json()
    assert [found["id"] for found in listed] == [first["id"], second["id"]]
    assert listed[0]["role"] == "viewer"
    assert (await vic.get(f"/api/crm/{first['id']}")).json()["role"] == "viewer"
    outsider = await join("oli")
    assert (await outsider.get(f"/api/teams/{team}/crm")).status_code == 404
    assert (await outsider.get(f"/api/crm/{first['id']}")).status_code == 404
    assert (await ada.get(f"/api/crm/{uuid4()}")).status_code == 404


async def test_a_team_member_without_a_crm_sees_an_empty_list(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    assert (await ada.get(f"/api/teams/{team}/crm")).json() == []


async def test_a_table_or_column_with_a_meaning_cannot_be_removed_or_changed_in_kind(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    stage = crm["roles"]["deals.stage"]
    value = crm["roles"]["deals.value"]
    company_link = crm["roles"]["people.company"]
    partner = await column_of(app, crm, "companies", "People")
    deals = crm["roles"]["deals"]
    refused = [
        ("DELETE", f"/api/tables/{deals}", None),
        ("DELETE", f"/api/columns/{stage}", None),
        ("DELETE", f"/api/columns/{company_link}", None),
        ("DELETE", f"/api/columns/{partner}", None),
        ("POST", f"/api/columns/{stage}", {"kind": "text"}),
        ("POST", f"/api/columns/{stage}?dry=true", {"kind": "text"}),
        ("POST", f"/api/columns/{value}", {"kind": "text"}),
    ]
    for method, path, body in refused:
        response = await ada.request(method, path, json=body)
        assert response.status_code == 409, path
        assert response.json()["detail"].startswith("This "), path


async def test_a_name_of_a_table_or_column_with_a_meaning_can_change(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    stage = crm["roles"]["deals.stage"]
    deals = crm["roles"]["deals"]
    assert (await ada.post(f"/api/columns/{stage}", json={"title": "Status"})).status_code == 204
    assert (await ada.post(f"/api/tables/{deals}", json={"title": "Offers"})).status_code == 204
    book = await shown(ada, crm["book_id"])
    assert "Offers" in [found["title"] for found in book["tables"]]
    assert (await column_named(app, deals, "Status")) == stage


async def test_a_column_without_a_meaning_can_go_and_its_kind_can_change(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    size = await column_of(app, crm, "companies", "Size")
    role = await column_of(app, crm, "people", "Role")
    assert (await ada.post(f"/api/columns/{size}", json={"kind": "text"})).status_code == 204
    assert (await ada.post(f"/api/columns/{role}", json={"kind": "long_text"})).status_code == 204
    assert (await ada.delete(f"/api/columns/{size}")).status_code == 204


def test_a_crm_needs_tables() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    with pytest.raises(ValidationError, match="TABLES_ENABLED"):
        Settings(_env_file=None, database_url=url, crm_enabled=True)  # pyright: ignore[reportCallIssue]
    on = {
        "_env_file": None,
        "database_url": url,
        "crm_enabled": True,
        "tables_enabled": True,
        "form_key": SecretStr("a long random key"),
    }
    assert Settings(**on).crm_enabled  # pyright: ignore[reportCallIssue]


async def test_the_crm_routes_and_setting_are_off_until_crm_is_turned_on(
    settings: Settings,
) -> None:
    for enabled in (False, True):
        settings.crm_enabled = enabled
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
        ):
            response = await client.get(f"/api/crm/{uuid4()}")
            assert response.status_code == (401 if enabled else 404)
            config = (await client.get("/api/config")).json()
            assert config["crm"] is enabled


async def test_won_and_lost_keep_their_ids_and_cannot_be_removed_from_the_stages(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    stage = crm["roles"]["deals.stage"]
    choices = stage_choices(await shown(ada, crm["book_id"]))

    def options(kept: list[dict[str, Any]]) -> dict[str, Any]:
        sent = [{"id": c["id"], "name": c["name"], "colour": c["colour"]} for c in kept]
        return {"kind": "choice", "options": {"choices": sent}}

    without_won = [c for c in choices if c["name"] != "Won"]
    refused = await ada.post(f"/api/columns/{stage}", json=options(without_won))
    assert refused.status_code == 409
    assert refused.json()["detail"] == STAGE_KEPT
    renamed = [dict(c, name="Closed won") if c["name"] == "Won" else c for c in choices]
    assert (await ada.post(f"/api/columns/{stage}", json=options(renamed))).status_code == 204
    dry = await ada.post(f"/api/columns/{stage}?dry=true", json=options(choices[:4]))
    assert dry.status_code == 409
    book = await shown(ada, crm["book_id"])
    assert "Closed won" in [c["name"] for c in stage_choices(book)]

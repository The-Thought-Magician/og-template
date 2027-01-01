"""The page of one CRM row: its cells with their meanings, the rows it links to with their names,
and its open tasks. Anyone who reads the CRM can read it; outsiders and other rows cannot."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_crm_books import crm_with_roles
from test_crm_tasks import task
from test_crm_timeline import people_and_deals
from test_tables_books import ok
from test_tables_rows import new_table
from test_teams import Join, add

from app.config import Settings
from app.crm.row_page import RowPage


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def page(client: AsyncClient, crm: str, row: str) -> dict[str, Any]:
    return dict((await ok(client.get(f"/api/crm/{crm}/rows/{row}"))).json())


async def test_a_deal_page_has_its_cells_its_links_and_its_open_tasks(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    deal = people["deal"]
    await task(ada, crm["id"], "Send terms", 0, row=deal)
    done = await task(ada, crm["id"], "Old call", 0, row=deal)
    await ok(ada.post(f"/api/crm-tasks/{done['id']}", json={"done": True}))
    body = await page(ada, crm["id"], deal)
    RowPage.model_validate(body)
    assert (body["table"], body["name"]) == ("deals", "Pilot")
    titles = {cell["meaning"]: cell for cell in body["cells"]}
    assert titles["deals.title"]["value"] == "Pilot"
    assert titles["deals.stage"]["title"] == "Stage"
    assert titles["deals.stage"]["kind"] == "choice"
    assert sorted((link["table"], link["name"]) for link in body["links"]) == [
        ("companies", "Acme"),
        ("people", "Ana"),
    ]
    assert [item["text"] for item in body["tasks"]] == ["Send terms"]
    assert body["tasks"][0]["row"]["id"] == deal


async def test_a_person_page_links_to_its_company_and_its_deals(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    body = await page(ada, crm["id"], people["ana"])
    assert body["table"] == "people"
    assert sorted((link["table"], link["name"]) for link in body["links"]) == [
        ("companies", "Acme"),
        ("deals", "Pilot"),
    ]
    assert {cell["meaning"] for cell in body["cells"]} >= {"people.name"}
    assert body["tasks"] == []


async def test_viewers_read_the_page_and_outsiders_and_other_rows_do_not(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await page(vic, crm["id"], people["ana"]))["name"] == "Ana"
    oli = await join("oli")
    assert (await oli.get(f"/api/crm/{crm['id']}/rows/{people['ana']}")).status_code == 404
    unknown_table = await ada.get(f"/api/crm/{crm['id']}/rows/{crm['roles']['people']}")
    assert unknown_table.status_code == 422


async def test_a_link_to_a_table_outside_the_crm_is_not_listed(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    outside = await new_table(ada, crm["book_id"], "Outside")
    body = {"title": "Outside", "kind": "link", "options": {"table": outside}}
    await ok(ada.post(f"/api/tables/{crm['roles']['people']}/columns", json=body))
    listed = await page(ada, crm["id"], people["ana"])
    assert sorted(link["table"] for link in listed["links"]) == ["companies", "deals"]

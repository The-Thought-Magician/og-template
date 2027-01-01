"""A CSV of people or companies: it goes through the import of Tables, then the likely duplicates
are listed."""

import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from test_crm_books import crm_with_roles
from test_tables_books import column_named, shown
from test_teams import Join, add

from app.config import Settings

PEOPLE_CSV = (
    "Name,Email,Phone\n"
    "Ana Ruiz,ANA@example.com,+44 20 7946 0101\n"
    "Bob,bob@example.com,\n"
    "Ana R,ana@example.com,44 20 7946-0101\n"
)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def into(app: FastAPI, crm: dict[str, Any], table: str, titles: list[tuple[str, str]]) -> str:
    """The query value that sends the file into a table of the CRM, pairing each title with one
    column of the table."""
    pairs = [
        {"from": title, "to": await column_named(app, crm["roles"][table], column)}
        for title, column in titles
    ]
    return json.dumps({"into": "existing", "table": crm["roles"][table], "columns": pairs})


async def post_csv(client: AsyncClient, crm: str, query: str, text: str) -> Response:
    return await client.post(
        f"/api/crm/{crm}/import",
        params={"into": query},
        content=text.encode(),
        headers={"Content-Type": "text/csv"},
    )


async def test_a_csv_of_people_is_imported_and_its_likely_duplicates_are_listed(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    query = await into(
        app, crm, "people", [("Name", "Name"), ("Email", "Email"), ("Phone", "Phone")]
    )
    response = await post_csv(ada, crm["id"], query, PEOPLE_CSV)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["imported"]["rows"] == 3
    assert body["imported"]["left_out"] == {}
    reasons = sorted(group["why"] for group in body["duplicates"]["groups"])
    assert reasons == ["Same email", "Same phone"]
    name = await column_named(app, crm["roles"]["people"], "Name")
    for group in body["duplicates"]["groups"]:
        assert sorted(row["cells"][name] for row in group["rows"]) == ["Ana R", "Ana Ruiz"]
    book = await shown(ada, crm["book_id"])
    people = next(found for found in book["tables"] if found["title"] == "People")
    assert people["rows"] == 3


async def test_a_csv_of_companies_lists_the_same_website(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    query = await into(app, crm, "companies", [("Name", "Name"), ("Site", "Site")])
    text = (
        "Name,Site\nAcme,https://www.acme.com/\nAcme Ltd,https://acme.com\nBeta,https://beta.io\n"
    )
    response = await post_csv(ada, crm["id"], query, text)
    assert response.status_code == 201, response.text
    groups = response.json()["duplicates"]["groups"]
    assert [group["why"] for group in groups] == ["Same website"]
    assert len(groups[0]["rows"]) == 2


async def test_a_file_goes_only_into_the_people_or_the_companies_of_the_crm(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    deals = await into(app, crm, "deals", [("Name", "Title")])
    refused = await post_csv(ada, crm["id"], deals, "Name\nPilot\n")
    assert refused.status_code == 422
    assert refused.json() == {"detail": "Pick the People or Companies table of this CRM."}
    other_table = json.dumps({"into": "existing", "table": str(uuid4()), "columns": []})
    assert (await post_csv(ada, crm["id"], other_table, "Name\nX\n")).status_code == 422
    book = json.dumps({"into": "book", "title": "Loose", "colour": "blue"})
    assert (await post_csv(ada, crm["id"], book, "Name\nX\n")).status_code == 422
    assert (await post_csv(ada, crm["id"], "{not json", "Name\nX\n")).status_code == 422


async def test_viewers_cannot_import_and_outsiders_see_nothing(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    query = await into(app, crm, "people", [("Name", "Name")])
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await post_csv(vic, crm["id"], query, "Name\nAna\n")).status_code == 403
    outsider = await join("oli")
    assert (await post_csv(outsider, crm["id"], query, "Name\nAna\n")).status_code == 404
    assert (await post_csv(ada, str(uuid4()), query, "Name\nAna\n")).status_code == 404

"""Embedding a form app: the maker lists the https sites that may frame it. Only https sites with
no path, user, query or fragment are kept, and the policy a page would send names exactly those."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from test_tables_books import column_named, first_table, make_book, ok
from test_teams import Join, make_team

from app.config import Settings
from app.forms_app.design import frame_ancestors


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


def design_with(**extra: object) -> dict[str, Any]:
    return {
        "pages": [
            {"key": "first", "questions": [{"key": "name", "kind": "text", "label": "Name2"}]}
        ],
        **extra,
    }


async def setup(join: Join) -> tuple[AsyncClient, str]:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    return ada, made["id"]


async def shown(client: AsyncClient, app_id: str) -> str | None:
    token = str((await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]).split(
        "#token="
    )[1]
    body = (await ok(client.post("/api/forms/show", json={"token": token}))).json()
    value = body.get("frame_ancestors")
    return value if value is None else str(value)


async def test_the_listed_sites_are_the_policy_of_the_form(join: Join, app: FastAPI) -> None:
    ada, made = await setup(join)
    sites = ["https://a.example", "https://b.example:8443/"]
    await ok(
        ada.post(f"/api/form-apps/{made}/design", json={"design": design_with(embed_sites=sites)})
    )
    assert await shown(ada, made) == "frame-ancestors https://a.example https://b.example:8443"


async def test_a_form_with_no_sites_cannot_be_framed(join: Join, app: FastAPI) -> None:
    ada, made = await setup(join)
    await ok(ada.post(f"/api/form-apps/{made}/design", json={"design": design_with()}))
    assert await shown(ada, made) == "frame-ancestors 'none'"


@pytest.mark.parametrize(
    "site",
    [
        "http://a.example",
        "https://",
        "https://user@a.example",
        "https://a.example/embed",
        "https://a.example?x=1",
        "https://a.example#top",
        "a.example",
        "https://a b.example",
        "https://a.example;script-src",
        "https://a.example:99999x",
    ],
)
async def test_a_site_that_is_not_an_https_origin_is_refused(
    join: Join, app: FastAPI, site: str
) -> None:
    ada, made = await setup(join)
    response = await ada.post(
        f"/api/form-apps/{made}/design", json={"design": design_with(embed_sites=[site])}
    )
    assert response.status_code == 422
    assert "Use a site as https://name" in response.text


async def test_at_most_twenty_sites_are_listed(join: Join, app: FastAPI) -> None:
    ada, made = await setup(join)
    sites = [f"https://site{number}.example" for number in range(21)]
    response = await ada.post(
        f"/api/form-apps/{made}/design", json={"design": design_with(embed_sites=sites)}
    )
    assert response.status_code == 422


async def test_a_plain_form_has_no_policy(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    column = await column_named(app, table, "Name")
    plain = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={"title": "Plain", "fields": [{"column": column, "label": "Name"}]},
        )
    )
    link = str((await ok(ada.post(f"/api/forms/{plain.json()['id']}/share"))).json()["link"])
    token = link.split("#token=")[1]
    body = (await ok(ada.post("/api/forms/show", json={"token": token}))).json()
    assert "frame_ancestors" not in body


def test_the_policy_names_each_site_once_in_its_https_origin() -> None:
    assert frame_ancestors([]) == "frame-ancestors 'none'"
    assert frame_ancestors(["https://a.example/"]) == "frame-ancestors https://a.example"


async def test_the_frame_policy_is_answered_to_anyone_for_an_open_form_with_a_link(
    join: Join, app: FastAPI
) -> None:
    ada, made = await setup(join)
    sites = ["https://a.example", "https://b.example:8443"]
    await ok(
        ada.post(f"/api/form-apps/{made}/design", json={"design": design_with(embed_sites=sites)})
    )
    await ok(ada.post(f"/api/forms/{made}/share"))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as visitor:
        framed = await ok(visitor.get(f"/api/forms/{made}/frame"))
    assert framed.text == "frame-ancestors https://a.example https://b.example:8443"
    assert framed.headers["Content-Security-Policy"] == framed.text
    assert framed.headers["Cache-Control"] == "no-store"


async def test_a_form_with_no_sites_is_framed_by_nobody(join: Join, app: FastAPI) -> None:
    ada, made = await setup(join)
    await ok(ada.post(f"/api/forms/{made}/share"))
    assert (await ok(ada.get(f"/api/forms/{made}/frame"))).text == "frame-ancestors 'none'"


async def test_the_frame_policy_needs_an_open_form_with_a_link(join: Join, app: FastAPI) -> None:
    ada, made = await setup(join)
    assert (await ada.get(f"/api/forms/{made}/frame")).status_code == 404
    await ok(ada.post(f"/api/forms/{made}/share"))
    await ok(ada.post(f"/api/form-apps/{made}/open", json={"open": False}))
    assert (await ada.get(f"/api/forms/{made}/frame")).status_code == 404
    await ok(ada.post(f"/api/form-apps/{made}/open", json={"open": True}))
    assert (await ok(ada.get(f"/api/forms/{made}/frame"))).status_code == 200
    assert (await ada.get(f"/api/forms/{uuid4()}/frame")).status_code == 404


async def test_a_plain_form_has_no_frame_policy(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    column = await column_named(app, table, "Name")
    plain = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={"title": "Plain", "fields": [{"column": column, "label": "Name"}]},
        )
    )
    form_id = plain.json()["id"]
    link = (await ok(ada.post(f"/api/forms/{form_id}/share"))).json()
    assert link["embed"] is None
    assert (await ada.get(f"/api/forms/{form_id}/frame")).status_code == 404


async def test_the_share_of_a_form_app_gives_its_embed_address(
    join: Join, app: FastAPI, settings: Settings
) -> None:
    ada, made = await setup(join)
    shared = (await ok(ada.post(f"/api/forms/{made}/share"))).json()
    assert shared["embed"] == f"{settings.web_origin}/form/embed/{made}"

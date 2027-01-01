"""Likely duplicates of people and companies, and joining two rows of one of them."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from test_crm_books import crm_with_roles
from test_crm_tasks import task
from test_crm_timeline import change, link, note, timeline
from test_files import FakeStorage, use_rustfs
from test_tables_books import column_named, ok
from test_teams import Join, add

from app.config import Settings
from app.models import File, RowFile, RowLink


@pytest.fixture
def storage(app: FastAPI) -> FakeStorage:
    app.state.storage = FakeStorage()
    return app.state.storage


pytestmark = pytest.mark.usefixtures("storage")


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.tables_enabled = True
    settings.crm_enabled = True
    settings.storage_provider = "rustfs"
    return settings


async def person(
    app: FastAPI, client: AsyncClient, crm: dict[str, Any], values: dict[str, str]
) -> str:
    """A person with the given text in each column, named by its title."""
    table = crm["roles"]["people"]
    cells = {await column_named(app, table, title): text for title, text in values.items()}
    body = {"rows": [{"cells": cells}]}
    return str((await ok(client.post(f"/api/tables/{table}/rows", json=body))).json()[0]["id"])


async def company(
    app: FastAPI, client: AsyncClient, crm: dict[str, Any], name: str, site: str
) -> str:
    table = crm["roles"]["companies"]
    cells = {
        await column_named(app, table, "Name"): name,
        await column_named(app, table, "Site"): site,
    }
    body = {"rows": [{"cells": cells}]}
    return str((await ok(client.post(f"/api/tables/{table}/rows", json=body))).json()[0]["id"])


async def found(
    client: AsyncClient, crm: str, table: str = "people"
) -> list[tuple[str, frozenset[str]]]:
    response = await client.get(f"/api/crm/{crm}/duplicates", params={"table": table})
    assert response.status_code == 200, response.text
    groups = response.json()["groups"]
    return [(group["why"], frozenset(row["id"] for row in group["rows"])) for group in groups]


async def test_people_with_one_email_phone_or_name_at_one_company_are_listed(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    acme = await company(app, ada, crm, "Acme", "https://acme.com")
    beta = await company(app, ada, crm, "Beta", "https://beta.io")
    ana = await person(
        app, ada, crm, {"Name": "Ana Ruiz", "Email": "ana@example.com", "Phone": "+44 20 7946 0101"}
    )
    await change(ada, roles["people"], ana, {roles["people.company"]: [acme]})
    twin = await person(
        app, ada, crm, {"Name": "ana ruiz", "Email": "ANA@example.com", "Phone": "44 20 7946-0101"}
    )
    await change(ada, roles["people"], twin, {roles["people.company"]: [acme]})
    await person(app, ada, crm, {"Name": "Cy", "Email": "cy@example.com"})
    elsewhere = await person(app, ada, crm, {"Name": "Ana Ruiz"})
    await change(ada, roles["people"], elsewhere, {roles["people.company"]: [beta]})
    pair = frozenset({ana, twin})
    assert sorted(await found(ada, crm["id"])) == [
        ("Same email", pair),
        ("Same name at one company", pair),
        ("Same phone", pair),
    ]


async def test_people_without_an_email_phone_or_company_are_not_matched(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    await person(app, ada, crm, {"Name": "Same"})
    await person(app, ada, crm, {"Name": "Same"})
    assert await found(ada, crm["id"]) == []


async def test_companies_with_one_website_are_listed_whatever_its_form(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    first = await company(app, ada, crm, "Acme", "https://www.acme.com/")
    second = await company(app, ada, crm, "Acme Ltd", "https://acme.com")
    third = await company(app, ada, crm, "ACME", "HTTPS://ACME.COM/")
    await company(app, ada, crm, "Beta", "https://beta.io")
    await company(app, ada, crm, "Nowhere", "")
    assert await found(ada, crm["id"], "companies") == [
        ("Same website", frozenset({first, second, third}))
    ]


async def test_duplicates_are_read_by_viewers_and_hidden_from_outsiders(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await vic.get(f"/api/crm/{crm['id']}/duplicates")).status_code == 200
    bad_table = await vic.get(f"/api/crm/{crm['id']}/duplicates", params={"table": "deals"})
    assert bad_table.status_code == 422
    outsider = await join("oli")
    assert (await outsider.get(f"/api/crm/{crm['id']}/duplicates")).status_code == 404
    assert (await ada.get(f"/api/crm/{uuid4()}/duplicates")).status_code == 404


class Pair:
    """Two people of one CRM, Ana (kept) and Ana Ruiz (dropped), linked to one company and one
    deal, with a note and a task on Ana Ruiz."""

    def __init__(
        self,
        ada: AsyncClient,
        team: str,
        crm: dict[str, Any],
        keep: str,
        drop: str,
        deal: str,
        acme: str,
    ) -> None:
        self.ada = ada
        self.team = team
        self.crm = crm
        self.keep = keep
        self.drop = drop
        self.deal = deal
        self.acme = acme


async def make_pair(join: Join, app: FastAPI) -> Pair:
    ada, team, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    acme = await company(app, ada, crm, "Acme", "https://acme.com")
    keep = await person(app, ada, crm, {"Name": "Ana", "Email": "ana@example.com"})
    drop = await person(app, ada, crm, {"Name": "Ana Ruiz", "Phone": "+44 7700 900123"})
    deal_table = roles["deals"]
    deal_cells = {await column_named(app, deal_table, "Title"): "Pilot"}
    body = {"rows": [{"cells": deal_cells}]}
    deal = str((await ok(ada.post(f"/api/tables/{deal_table}/rows", json=body))).json()[0]["id"])
    await link(ada, roles["people"], keep, roles["people.company"], [acme])
    await link(ada, roles["people"], drop, roles["people.company"], [acme])
    await link(ada, deal_table, deal, roles["deals.people"], [keep, drop])
    await note(ada, crm["id"], drop, "Met her")
    await task(ada, crm["id"], "Follow up", 0, row=drop)
    await ok(ada.post(f"/api/rows/{drop}/comments", json={"text": "Call back"}))
    return Pair(ada, team, crm, keep, drop, deal, acme)


async def test_two_rows_are_joined_with_the_values_chosen_and_their_links_moved(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    ada, crm = pair.ada, pair.crm
    name = await column_named(app, crm["roles"]["people"], "Name")
    phone = await column_named(app, crm["roles"]["people"], "Phone")
    response = await ada.post(
        f"/api/crm/{crm['id']}/merge",
        json={"keep": pair.keep, "drop": pair.drop, "take": {name: "drop"}},
    )
    assert response.status_code == 204
    kept = (await ok(ada.get(f"/api/rows/{pair.keep}"))).json()
    assert kept["cells"][name] == "Ana Ruiz"
    assert kept["cells"][phone] == "+44 7700 900123"
    assert (await ada.get(f"/api/rows/{pair.drop}")).status_code == 404
    texts = [entry["text"] for entry in await timeline(ada, crm["id"], pair.keep)]
    assert "Met her" in texts and "Joined with Ana Ruiz. Lost: Name: Ana" in texts
    comments = (await ok(ada.get(f"/api/rows/{pair.keep}/comments"))).json()
    assert [comment["text"] for comment in comments] == ["Call back"]
    listed = (await ok(ada.get(f"/api/crm/{crm['id']}/tasks", params={"everyone": True}))).json()
    assert [item["row"]["id"] for item in listed["today"]] == [pair.keep]
    deal_cells = (await ok(ada.get(f"/api/rows/{pair.deal}"))).json()["cells"]
    linked = await column_named(app, crm["roles"]["deals"], "People")
    assert [item["id"] for item in deal_cells[linked]["rows"]] == [pair.keep]
    history = (await ok(ada.get(f"/api/rows/{pair.keep}/history"))).json()
    changed = [cell["column_id"] for entry in history for cell in entry["cells"]]
    assert name in changed
    assert (await ada.get(f"/api/crm/{crm['id']}/duplicates")).status_code == 200


async def test_a_value_the_dropped_row_does_not_have_is_taken_as_empty(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    email = await column_named(app, pair.crm["roles"]["people"], "Email")
    response = await pair.ada.post(
        f"/api/crm/{pair.crm['id']}/merge",
        json={"keep": pair.keep, "drop": pair.drop, "take": {email: "drop"}},
    )
    assert response.status_code == 204
    kept = (await ok(pair.ada.get(f"/api/rows/{pair.keep}"))).json()
    assert kept["cells"][email] is None


async def test_a_value_kept_on_purpose_stays_empty_and_a_lost_value_is_written(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    phone = await column_named(app, pair.crm["roles"]["people"], "Phone")
    response = await pair.ada.post(
        f"/api/crm/{pair.crm['id']}/merge",
        json={"keep": pair.keep, "drop": pair.drop, "take": {phone: "keep"}},
    )
    assert response.status_code == 204
    kept = (await ok(pair.ada.get(f"/api/rows/{pair.keep}"))).json()
    assert kept["cells"][phone] is None
    texts = [entry["text"] for entry in await timeline(pair.ada, pair.crm["id"], pair.keep)]
    assert "Joined with Ana Ruiz. Lost: Name: Ana Ruiz; Phone: +44 7700 900123" in texts


async def add_file_column(ada: AsyncClient, crm: dict[str, Any]) -> str:
    body = {"title": "Files", "kind": "file", "options": {}}
    column = await ok(ada.post(f"/api/tables/{crm['roles']['people']}/columns", json=body))
    return str(column.json()["id"])


async def file_rows(app: FastAPI, row: str, column: str, count: int) -> None:
    """Puts `count` ready files in one file cell, without the upload routes."""
    async with app.state.sessions.begin() as session:
        for _ in range(count):
            file_id = uuid4()
            session.add(
                File(
                    id=file_id,
                    key=str(file_id),
                    name="doc.pdf",
                    content_type="application/pdf",
                    size=10,
                    state="ready",
                )
            )
            await session.flush()
            session.add(RowFile(column_id=UUID(column), row_id=UUID(row), file_id=file_id))


async def test_files_comments_tasks_and_links_of_both_rows_all_move_to_the_kept_one(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    files = await add_file_column(pair.ada, pair.crm)
    await file_rows(app, pair.keep, files, 2)
    await file_rows(app, pair.drop, files, 3)
    await ok(pair.ada.post(f"/api/rows/{pair.keep}/comments", json={"text": "Mine"}))
    response = await pair.ada.post(
        f"/api/crm/{pair.crm['id']}/merge", json={"keep": pair.keep, "drop": pair.drop}
    )
    assert response.status_code == 204, response.text
    async with app.state.sessions() as session:
        held = await session.scalar(select(func.count()).where(RowFile.row_id == UUID(pair.keep)))
        gone = await session.scalar(select(func.count()).where(RowFile.row_id == UUID(pair.drop)))
    assert (held, gone) == (5, 0)
    comments = (await ok(pair.ada.get(f"/api/rows/{pair.keep}/comments"))).json()
    assert sorted(comment["text"] for comment in comments) == ["Call back", "Mine"]


async def test_a_join_that_would_put_over_100_links_in_a_cell_is_refused(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    ada, crm = pair.ada, pair.crm
    roles = crm["roles"]
    acme = pair.acme
    made = await ok(
        ada.post(
            f"/api/tables/{roles['companies']}/rows",
            json={"rows": [{"cells": {}} for _ in range(100)]},
        )
    )
    companies = [str(row["id"]) for row in made.json()]
    await link(ada, roles["people"], pair.keep, roles["people.company"], [acme, *companies[:99]])
    await link(ada, roles["people"], pair.drop, roles["people.company"], companies[99:])
    url = f"/api/crm/{crm['id']}/merge"
    refused = await ada.post(url, json={"keep": pair.keep, "drop": pair.drop})
    assert refused.status_code == 409
    assert (await ada.get(f"/api/rows/{pair.drop}")).status_code == 200
    kept = (await ok(ada.get(f"/api/rows/{pair.keep}"))).json()
    assert len(kept["cells"][roles["people.company"]]["rows"]) == 100


async def test_a_join_that_would_put_over_20_files_in_a_cell_is_refused(
    join: Join, app: FastAPI
) -> None:
    pair = await make_pair(join, app)
    files = await add_file_column(pair.ada, pair.crm)
    await file_rows(app, pair.keep, files, 10)
    await file_rows(app, pair.drop, files, 11)
    url = f"/api/crm/{pair.crm['id']}/merge"
    refused = await pair.ada.post(url, json={"keep": pair.keep, "drop": pair.drop})
    assert refused.status_code == 409
    assert (await pair.ada.get(f"/api/rows/{pair.drop}")).status_code == 200
    async with app.state.sessions() as session:
        held = await session.scalar(select(func.count()).where(RowFile.row_id == UUID(pair.keep)))
    assert held == 10


async def test_deals_cannot_be_joined(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    deals = crm["roles"]["deals"]
    made = await ok(
        ada.post(f"/api/tables/{deals}/rows", json={"rows": [{"cells": {}}, {"cells": {}}]})
    )
    first, second = [str(row["id"]) for row in made.json()]
    response = await ada.post(f"/api/crm/{crm['id']}/merge", json={"keep": first, "drop": second})
    assert response.status_code == 422
    assert response.json() == {"detail": "Only people and companies can be joined."}


async def test_a_merge_refuses_bad_pairs_and_changes_nothing(join: Join, app: FastAPI) -> None:
    pair = await make_pair(join, app)
    ada, crm = pair.ada, pair.crm
    link_column = crm["roles"]["people.company"]
    url = f"/api/crm/{crm['id']}/merge"
    assert (await ada.post(url, json={"keep": pair.keep, "drop": pair.keep})).status_code == 422
    other_kind = await ada.post(url, json={"keep": pair.keep, "drop": pair.acme})
    assert other_kind.status_code == 422
    assert other_kind.json() == {"detail": "Pick two rows of the same table."}
    linked = await ada.post(
        url, json={"keep": pair.keep, "drop": pair.drop, "take": {link_column: "drop"}}
    )
    assert linked.status_code == 422
    unknown = await ada.post(url, json={"keep": pair.keep, "drop": str(uuid4())})
    assert unknown.status_code == 422
    assert (await ada.get(f"/api/rows/{pair.drop}")).status_code == 200


async def test_only_members_join_rows(join: Join, app: FastAPI) -> None:
    pair = await make_pair(join, app)
    url = f"/api/crm/{pair.crm['id']}/merge"
    body = {"keep": pair.keep, "drop": pair.drop}
    vic = await join("vic")
    await add(app, pair.team, "vic", "viewer")
    assert (await vic.post(url, json=body)).status_code == 403
    outsider = await join("oli")
    assert (await outsider.post(url, json=body)).status_code == 404


async def test_a_file_both_rows_had_in_one_cell_is_kept_once(join: Join, app: FastAPI) -> None:
    pair = await make_pair(join, app)
    files = await add_file_column(pair.ada, pair.crm)
    file_id = uuid4()
    async with app.state.sessions.begin() as session:
        session.add(
            File(
                id=file_id,
                key=str(file_id),
                name="doc.pdf",
                content_type="application/pdf",
                size=10,
                state="ready",
            )
        )
        await session.flush()
        for row in (pair.keep, pair.drop):
            session.add(RowFile(column_id=UUID(files), row_id=UUID(row), file_id=file_id))
    response = await pair.ada.post(
        f"/api/crm/{pair.crm['id']}/merge", json={"keep": pair.keep, "drop": pair.drop}
    )
    assert response.status_code == 204, response.text
    async with app.state.sessions() as session:
        held = await session.scalar(select(func.count()).where(RowFile.row_id == UUID(pair.keep)))
    assert held == 1


async def test_a_join_of_the_same_values_writes_no_lost_value(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    keep = await person(app, ada, crm, {"Name": "Ana"})
    drop = await person(app, ada, crm, {"Name": "Ana"})
    response = await ada.post(f"/api/crm/{crm['id']}/merge", json={"keep": keep, "drop": drop})
    assert response.status_code == 204
    texts = [entry["text"] for entry in await timeline(ada, crm["id"], keep)]
    assert texts == ["Joined with Ana"]


async def test_a_link_between_the_two_joined_rows_is_gone(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = crm["roles"]["people"]
    # A person without a name is matched by the email alone.
    keep = await person(app, ada, crm, {"Email": "bo@acme.com"})
    drop = await person(app, ada, crm, {"Name": "Bo", "Email": "bo@acme.com"})
    assert await found(ada, crm["id"]) == [("Same email", frozenset({keep, drop}))]
    knows = {"title": "Knows", "kind": "link", "options": {"table": people}}
    made = (await ok(ada.post(f"/api/tables/{people}/columns", json=knows))).json()["id"]
    body = {"rows": [{"id": drop, "cells": {made: [keep]}}]}
    await ok(ada.post(f"/api/tables/{people}/rows/change", json=body))
    await ok(ada.post(f"/api/crm/{crm['id']}/merge", json={"keep": keep, "drop": drop}))
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(RowLink)) == 0

"""The timeline of a CRM row: what can be written, who may read it, what links to what, and the
stage moves that are written by themselves."""

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from test_crm_books import crm_with_roles, make_crm
from test_tables_books import column_named, make_book, ok, shown
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import CrmEntry, Meeting


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def add_row(app: FastAPI, client: AsyncClient, table: str, title: str, text: str) -> str:
    """A row of the table with its first column, which is named by `title`, set to `text`."""
    key = await column_named(app, table, title)
    body = {"rows": [{"cells": {key: text}}]}
    return str((await ok(client.post(f"/api/tables/{table}/rows", json=body))).json()[0]["id"])


async def change(client: AsyncClient, table: str, row: str, cells: dict[str, Any]) -> None:
    await ok(
        client.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": cells}]}
        )
    )


async def link(client: AsyncClient, table: str, row: str, column: str, ids: list[str]) -> None:
    await change(client, table, row, {column: ids})


def stage_id(book: dict[str, Any], name: str) -> str:
    tables = {found["title"]: found for found in book["tables"]}
    columns = {found["title"]: found for found in tables["Deals"]["columns"]}
    choices = columns["Stage"]["options"]["choices"]
    return next(str(choice["id"]) for choice in choices if choice["name"] == name)


async def note(client: AsyncClient, crm: str, row: str, text: str) -> dict[str, Any]:
    response = await ok(
        client.post(f"/api/crm/{crm}/rows/{row}/entries", json={"kind": "note", "text": text})
    )
    return dict(response.json())


async def timeline(client: AsyncClient, crm: str, row: str) -> list[dict[str, Any]]:
    return list((await ok(client.get(f"/api/crm/{crm}/rows/{row}/timeline"))).json())


async def people_and_deals(
    app: FastAPI, client: AsyncClient, crm: dict[str, Any]
) -> dict[str, str]:
    """A company, a person in it and a deal with that person, in the CRM's tables."""
    roles = crm["roles"]
    acme = await add_row(app, client, roles["companies"], "Name", "Acme")
    ana = await add_row(app, client, roles["people"], "Name", "Ana")
    other = await add_row(app, client, roles["people"], "Name", "Bob")
    deal = await add_row(app, client, roles["deals"], "Title", "Pilot")
    await link(client, roles["people"], ana, roles["people.company"], [acme])
    await link(client, roles["deals"], deal, roles["deals.people"], [ana])
    await link(client, roles["deals"], deal, roles["deals.company"], [acme])
    return {"acme": acme, "ana": ana, "bob": other, "deal": deal}


async def test_a_note_is_written_and_read_back_with_its_row_and_person(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    entry = await note(ada, crm["id"], ana, "Called her")
    assert entry["kind"] == "note"
    assert entry["text"] == "Called her"
    assert entry["days"] is None
    assert entry["by"] == "Team member"
    assert entry["row"] == {"id": ana, "name": "Ana"}
    assert entry["meeting"] is None
    assert [found["id"] for found in await timeline(ada, crm["id"], ana)] == [entry["id"]]


async def test_a_call_or_email_is_written_with_its_time(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    when = "2026-12-30T09:15:00+05:30"
    response = await ok(
        ada.post(
            f"/api/crm/{crm['id']}/rows/{ana}/entries",
            json={"kind": "call", "text": "Rang", "when": when},
        )
    )
    assert response.json()["at"] == "2026-12-30T03:45:00Z"
    response = await ok(
        ada.post(f"/api/crm/{crm['id']}/rows/{ana}/entries", json={"kind": "email", "text": "Sent"})
    )
    assert response.json()["kind"] == "email"


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "note"},
        {"kind": "call", "text": "   "},
        {"kind": "meeting"},
        {"kind": "note", "text": "Hi", "meeting": "00000000-0000-0000-0000-000000000001"},
        {"kind": "mail", "text": "Hi"},
        {"kind": "note", "text": "Hi", "when": "2026-12-30T09:15:00"},
    ],
)
async def test_an_entry_needs_a_kind_its_text_or_meeting_and_a_time_zone(
    join: Join, app: FastAPI, body: dict[str, Any]
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    response = await ada.post(f"/api/crm/{crm['id']}/rows/{ana}/entries", json=body)
    assert response.status_code == 422


async def test_a_row_of_another_crm_or_of_another_table_is_refused(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    other = await make_crm(ada, team, "EUR")
    other_person = await add_row(app, ada, other["roles"]["people"], "Name", "Cy")
    extra = await ok(ada.post(f"/api/books/{crm['book_id']}/tables", json={"title": "Extra"}))
    extra_row = await add_row(app, ada, str(extra.json()["id"]), "Name", "Loose")
    plain = await make_book(ada, team, "Plan")
    plain_table = (await shown(ada, plain))["tables"][0]["id"]
    plain_row = await add_row(app, ada, plain_table, "Name", "Plain")
    for row in (other_person, extra_row, plain_row, str(uuid4())):
        response = await ada.post(
            f"/api/crm/{crm['id']}/rows/{row}/entries", json={"kind": "note", "text": "x"}
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "Pick a person, company or deal of this CRM."}
        assert (await ada.get(f"/api/crm/{crm['id']}/rows/{row}/timeline")).status_code == 422


async def test_viewers_read_the_timeline_and_outsiders_do_not(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    await note(ada, crm["id"], ana, "Hi")
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert len(await timeline(vic, crm["id"], ana)) == 1
    refused = await vic.post(
        f"/api/crm/{crm['id']}/rows/{ana}/entries", json={"kind": "note", "text": "x"}
    )
    assert refused.status_code == 403
    outsider = await join("oli")
    assert (await outsider.get(f"/api/crm/{crm['id']}/rows/{ana}/timeline")).status_code == 404
    unknown = await ada.get(f"/api/crm/{uuid4()}/rows/{ana}/timeline")
    assert unknown.status_code == 404


async def test_a_deal_shows_its_people_and_company_and_each_shows_the_deal(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    rows = await people_and_deals(app, ada, crm)
    await note(ada, crm["id"], rows["ana"], "Ana note")
    await note(ada, crm["id"], rows["acme"], "Acme note")
    await note(ada, crm["id"], rows["deal"], "Deal note")
    await note(ada, crm["id"], rows["bob"], "Bob note")

    def texts(entries: list[dict[str, Any]]) -> set[str]:
        return {entry["text"] for entry in entries}

    assert texts(await timeline(ada, crm["id"], rows["deal"])) == {
        "Ana note",
        "Acme note",
        "Deal note",
    }
    assert texts(await timeline(ada, crm["id"], rows["acme"])) == {
        "Ana note",
        "Acme note",
        "Deal note",
    }
    assert texts(await timeline(ada, crm["id"], rows["ana"])) == {
        "Ana note",
        "Acme note",
        "Deal note",
    }
    assert texts(await timeline(ada, crm["id"], rows["bob"])) == {"Bob note"}


async def test_a_meeting_shared_with_the_team_goes_on_the_timeline(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    await join("oli")
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    other_team = await make_team(ada, "Other")
    owner = await user_id(app, "ada")
    async with app.state.sessions.begin() as session:
        kickoff = Meeting(id=uuid4(), owner_id=owner, team_id=UUID(team), title="Kickoff")
        elsewhere = Meeting(id=uuid4(), owner_id=owner, team_id=UUID(other_team), title="Else")
        private = Meeting(id=uuid4(), owner_id=await user_id(app, "oli"), title="Private")
        session.add_all([kickoff, elsewhere, private])
    at = "2026-12-30T09:15:00+05:30"
    entry = (
        await ok(
            ada.post(
                f"/api/crm/{crm['id']}/rows/{ana}/entries",
                json={"kind": "meeting", "meeting": str(kickoff.id), "when": at},
            )
        )
    ).json()
    assert entry["text"] == "Kickoff"
    assert entry["meeting"] == {"id": str(kickoff.id), "name": "Kickoff"}
    assert entry["at"] == "2026-12-30T03:45:00Z"
    wrong = await ada.post(
        f"/api/crm/{crm['id']}/rows/{ana}/entries",
        json={"kind": "meeting", "meeting": str(elsewhere.id)},
    )
    assert wrong.status_code == 422
    hidden = await ada.post(
        f"/api/crm/{crm['id']}/rows/{ana}/entries",
        json={"kind": "meeting", "meeting": str(private.id)},
    )
    assert hidden.status_code == 404


async def test_a_stage_move_is_written_to_the_deal_with_the_days_it_stood(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    deals = crm["roles"]["deals"]
    book = await shown(ada, crm["book_id"])
    stage = crm["roles"]["deals.stage"]
    deal = await add_row(app, ada, deals, "Title", "Pilot")
    await change(ada, deals, deal, {stage: stage_id(book, "Talking")})
    first = await timeline(ada, crm["id"], deal)
    assert [(entry["kind"], entry["text"], entry["days"]) for entry in first] == [
        ("stage", "Moved to Talking", 0)
    ]
    await change(ada, deals, deal, {stage: stage_id(book, "Talking")})
    await change(ada, deals, deal, {stage: None})
    await change(ada, deals, deal, {crm["roles"]["deals.title"]: "Renamed"})
    assert len(await timeline(ada, crm["id"], deal)) == 1
    async with app.state.sessions.begin() as session:
        await session.execute(update(CrmEntry).values(at=CrmEntry.at - timedelta(days=3)))
    await change(ada, deals, deal, {stage: stage_id(book, "Offer")})
    texts = [(entry["text"], entry["days"]) for entry in await timeline(ada, crm["id"], deal)]
    assert texts[0] == ("Moved to Offer", 3)


async def test_a_stage_move_of_a_row_outside_the_deals_is_not_written(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    acme = await add_row(app, ada, roles["companies"], "Name", "Acme")
    await change(ada, roles["companies"], acme, {roles["companies.name"]: "Acme Ltd"})
    assert await timeline(ada, crm["id"], acme) == []


async def test_the_deal_stage_move_is_recorded_with_the_person_who_made_it(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    deals = crm["roles"]["deals"]
    book = await shown(ada, crm["book_id"])
    deal = await add_row(app, mia, deals, "Title", "Pilot")
    await change(mia, deals, deal, {crm["roles"]["deals.stage"]: stage_id(book, "Offer")})
    entry = (await timeline(ada, crm["id"], deal))[0]
    assert entry["by"] == "Team member"
    async with app.state.sessions() as session:
        saved = await session.get(CrmEntry, UUID(entry["id"]))
    assert saved is not None and saved.user_id == await user_id(app, "mia")


async def test_the_writer_or_an_owner_corrects_and_removes_a_note_call_email_or_meeting(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    ana = people["ana"]
    url = f"/api/crm/{crm['id']}/rows/{ana}/entries"
    mine = (await ok(ada.post(url, json={"kind": "note", "text": "Wrong"}))).json()
    theirs = (await ok(mia.post(url, json={"kind": "call", "text": "Called"}))).json()
    changed = await mia.post(
        f"/api/crm/{crm['id']}/entries/{mine['id']}", json={"text": "Mine, changed"}
    )
    assert changed.status_code == 403
    assert changed.json() == {"detail": "Only who wrote a line, or an owner, can change it."}
    fixed = await ok(
        mia.post(
            f"/api/crm/{crm['id']}/entries/{theirs['id']}",
            json={"text": "Called twice", "when": "2026-02-03T10:00:00Z"},
        )
    )
    assert fixed.json()["text"] == "Called twice"
    assert fixed.json()["at"].startswith("2026-02-03T10:00:00")
    await ok(ada.post(f"/api/crm/{crm['id']}/entries/{theirs['id']}", json={"text": "Owner fix"}))
    edited = await ok(
        ada.post(f"/api/crm/{crm['id']}/entries/{mine['id']}", json={"text": "Right"})
    )
    assert edited.json()["text"] == "Right"
    texts = [entry["text"] for entry in await timeline(ada, crm["id"], ana)]
    assert "Right" in texts and "Owner fix" in texts
    removed = await mia.delete(f"/api/crm/{crm['id']}/entries/{mine['id']}")
    assert removed.status_code == 403
    await ok(mia.delete(f"/api/crm/{crm['id']}/entries/{theirs['id']}"))
    await ok(ada.delete(f"/api/crm/{crm['id']}/entries/{mine['id']}"))
    assert await timeline(ada, crm["id"], ana) == []


async def test_mine_says_which_lines_the_caller_wrote(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    ana = people["ana"]
    url = f"/api/crm/{crm['id']}/rows/{ana}/entries"
    hers = (await ok(ada.post(url, json={"kind": "note", "text": "Ada's"}))).json()
    his = (await ok(mia.post(url, json={"kind": "call", "text": "Mia's"}))).json()
    assert hers["mine"] is True
    assert his["mine"] is True
    mine_for_mia = {found["text"]: found["mine"] for found in await timeline(mia, crm["id"], ana)}
    assert mine_for_mia == {"Ada's": False, "Mia's": True}
    mine_for_ada = {found["text"]: found["mine"] for found in await timeline(ada, crm["id"], ana)}
    assert mine_for_ada == {"Ada's": True, "Mia's": False}


async def test_a_line_can_be_moved_in_time_alone(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    line = await note(ada, crm["id"], people["ana"], "Later")
    moved = await ok(
        ada.post(
            f"/api/crm/{crm['id']}/entries/{line['id']}",
            json={"when": "2026-03-04T08:00:00Z"},
        )
    )
    assert moved.json()["text"] == "Later"
    assert moved.json()["at"].startswith("2026-03-04T08:00:00")


async def test_stage_and_joined_lines_cannot_be_changed_or_removed(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    deals = crm["roles"]["deals"]
    book = await shown(ada, crm["book_id"])
    await change(ada, deals, people["deal"], {crm["roles"]["deals.stage"]: stage_id(book, "Offer")})
    stage_line = (await timeline(ada, crm["id"], people["deal"]))[0]
    other = await add_row(app, ada, crm["roles"]["people"], "Name", "Cy")
    await ok(
        ada.post(
            f"/api/crm/{crm['id']}/merge",
            json={"keep": other, "drop": people["bob"]},
        )
    )
    joined = [e for e in await timeline(ada, crm["id"], other) if e["kind"] == "joined"]
    for line in (stage_line, *joined):
        for method in ("POST", "DELETE"):
            response = await ada.request(
                method, f"/api/crm/{crm['id']}/entries/{line['id']}", json={"text": "x"}
            )
            assert response.status_code == 409, (method, line["kind"])
            assert response.json() == {
                "detail": "Only notes, calls, emails and meetings can be changed or removed."
            }


async def test_a_line_of_another_crm_or_an_outsider_is_not_found(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    people = await people_and_deals(app, ada, crm)
    line = await note(ada, crm["id"], people["ana"], "Hello")
    other_crm = await make_crm(ada, crm["team_id"], "EUR")
    wrong = await ada.post(f"/api/crm/{other_crm['id']}/entries/{line['id']}", json={"text": "x"})
    assert wrong.status_code == 404
    oli = await join("oli")
    assert (await oli.delete(f"/api/crm/{crm['id']}/entries/{line['id']}")).status_code == 404
    missing = await ada.delete(f"/api/crm/{crm['id']}/entries/{uuid4()}")
    assert missing.status_code == 404
    vic = await join("vic")
    await add(app, crm["team_id"], "vic", "viewer")
    assert (await vic.delete(f"/api/crm/{crm['id']}/entries/{line['id']}")).status_code == 403

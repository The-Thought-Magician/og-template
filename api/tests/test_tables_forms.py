"""Forms of a table: who makes, changes, copies, closes and deletes them, what a form may ask,
the 20 a table, and what a change of a column must leave alone."""

from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from live_fake import Silent, use
from pydantic import SecretStr
from test_files import FakeStorage, use_rustfs
from test_tables_books import (
    column_kind,
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    shown,
)
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import TableForm
from app.tables.form_rules import KIND_NOT_ASKED
from app.teams import RANK

Route = tuple[str, str, str | None, str, int]

ROUTES: list[Route] = [
    ("GET", "/api/tables/{table}/forms", None, "viewer", 200),
    ("POST", "/api/tables/{table}/forms", "new", "member", 201),
    ("POST", "/api/forms/{form}", "title", "member", 204),
    ("POST", "/api/forms/{form}/copy", None, "member", 201),
    ("DELETE", "/api/forms/{form}", None, "member", 204),
    ("POST", "/api/forms/{form}/limit", "limit", "owner", 204),
    ("POST", "/api/forms/{form}/share", None, "owner", 201),
    ("DELETE", "/api/forms/{form}/share", None, "owner", 204),
]

FORM_KINDS = (
    "text",
    "long_text",
    "url",
    "email",
    "phone",
    "number",
    "checkbox",
    "date",
    "choice",
    "choices",
    "rating",
)
REFUSED_KINDS = ("person", "created_at", "updated_at", "created_by")


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.form_key = SecretStr("forms test key")
    return settings


@pytest.fixture(params=ROUTES, ids=lambda route: f"{route[0]} {route[1]}")
def route(request: pytest.FixtureRequest) -> Route:
    return cast(Route, request.param)


@pytest.fixture(params=["owner", "member", "viewer", "outsider", "unknown"])
def who(request: pytest.FixtureRequest) -> str:
    return cast(str, request.param)


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    """Ada's team, a book and its first table: Name, Notes and Status."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    return ada, team, book, await first_table(app, book)


def ask(column: str, label: str = "Question", **extra: object) -> dict[str, Any]:
    return {"column": column, "label": label, **extra}


async def make(
    client: AsyncClient, table: str, fields: list[dict[str, Any]], **extra: object
) -> dict[str, Any]:
    body: dict[str, Any] = {"title": "Join", "fields": fields, **extra}
    return (await ok(client.post(f"/api/tables/{table}/forms", json=body))).json()


async def listed(client: AsyncClient, table: str) -> list[dict[str, Any]]:
    return (await ok(client.get(f"/api/tables/{table}/forms"))).json()


async def stored(app: FastAPI, form: str) -> TableForm | None:
    async with app.state.sessions() as session:
        return await session.get(TableForm, UUID(form))


def body_for(kind: str | None, column: str) -> dict[str, Any] | None:
    if kind == "new":
        return {"title": "New", "fields": [{"column": column, "label": "Notes"}]}
    if kind == "title":
        return {"title": "Changed"}
    if kind == "limit":
        return {"daily_limit": 5}
    return None


async def test_a_member_makes_a_form_with_its_fields_and_defaults(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(
        ada,
        table,
        [ask(notes, "Your notes", help="Be brief", required=True)],
        about="About",
        thanks="Ta",
    )
    assert form["title"] == "Join"
    assert form["about"] == "About"
    assert form["thanks"] == "Ta"
    assert form["open"] is True
    assert form["daily_limit"] == 200
    assert form["shared"] is False
    assert form["fields"] == [
        {"column": notes, "label": "Your notes", "help": "Be brief", "required": True}
    ]
    kept = await stored(app, form["id"])
    assert kept is not None
    assert kept.token_hash is None


async def test_a_form_gets_the_default_thanks_and_the_defaults_of_each_field(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [{"column": notes, "label": "Notes"}])
    assert form["thanks"] == "Thank you. Your answer is in."
    assert form["about"] == ""
    assert form["open"] is True
    assert form["fields"] == [{"column": notes, "label": "Notes", "help": "", "required": False}]


@pytest.mark.parametrize("kind", FORM_KINDS)
async def test_every_kind_a_person_can_fill_can_be_asked(
    join: Join, app: FastAPI, kind: str
) -> None:
    ada, _, _, table = await setup(join, app)
    options: dict[str, Any] = {}
    if kind in ("choice", "choices"):
        options = {"choices": [{"name": "Yes", "colour": "blue"}]}
    column = await column_named_or_new(ada, table, f"Asked {kind}", kind, options)
    form = await make(ada, table, [ask(column, kind)])
    assert form["fields"][0]["column"] == column


@pytest.mark.parametrize("kind", REFUSED_KINDS)
async def test_a_form_refuses_the_kinds_a_person_cannot_fill(
    join: Join, app: FastAPI, kind: str
) -> None:
    ada, _, _, table = await setup(join, app)
    column = await column_named_or_new(ada, table, f"Not {kind}", kind)
    response = await ada.post(
        f"/api/tables/{table}/forms",
        json={"title": "Join", "fields": [ask(column)]},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == KIND_NOT_ASKED


async def test_a_form_without_a_limit_takes_200_answers_a_day(join: Join, app: FastAPI) -> None:
    _, _, _, table = await setup(join, app)
    async with app.state.sessions.begin() as session:
        form = TableForm(
            table_id=UUID(table), title="Join", about="", fields=[], thanks="", open=True
        )
        session.add(form)
        await session.flush()
        assert form.daily_limit == 200


async def test_a_file_column_cannot_be_asked_once_files_are_on(
    join: Join, app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    app.state.storage = FakeStorage()
    ada, _, _, table = await setup(join, app)
    column = await column_named_or_new(ada, table, "Docs", "file")
    response = await ada.post(
        f"/api/tables/{table}/forms", json={"title": "Join", "fields": [ask(column)]}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == KIND_NOT_ASKED


async def test_a_link_column_cannot_be_asked(join: Join, app: FastAPI) -> None:
    ada, _, book, table = await setup(join, app)
    other = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Other"}))).json()
    link = await column_named_or_new(ada, table, "Other", "link", {"table": other["id"]})
    response = await ada.post(
        f"/api/tables/{table}/forms", json={"title": "Join", "fields": [ask(link)]}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == KIND_NOT_ASKED


async def test_a_field_names_a_column_of_this_table_once_and_with_a_label(
    join: Join, app: FastAPI
) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    other = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Other"}))).json()
    other_name = await column_named(app, other["id"], "Name")
    url = f"/api/tables/{table}/forms"
    cases = [
        ([ask(other_name)], "Pick a column of this table."),
        ([ask(notes), ask(notes)], "Ask for each column once."),
        ([ask(notes, "   ")], None),
        ([], None),
    ]
    for fields, message in cases:
        response = await ada.post(url, json={"title": "Join", "fields": fields})
        assert response.status_code == 422, fields
        if message is not None:
            assert response.json()["detail"] == message


async def test_a_table_holds_twenty_forms_and_no_more(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    for _ in range(20):
        await make(ada, table, [ask(notes)])
    response = await ada.post(
        f"/api/tables/{table}/forms", json={"title": "Join", "fields": [ask(notes)]}
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "A table holds 20 forms."


async def test_the_list_is_oldest_first_and_every_member_sees_it(join: Join, app: FastAPI) -> None:
    ada, team, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    first = await make(ada, table, [ask(notes)], title="First")
    second = await make(ada, table, [ask(notes)], title="Second")
    bob = await join("bob")
    await add(app, team, "bob", "viewer")
    assert [form["id"] for form in await listed(bob, table)] == [first["id"], second["id"]]
    assert [form["title"] for form in await listed(ada, table)] == ["First", "Second"]


async def test_a_member_changes_only_the_parts_that_are_given(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    form = await make(ada, table, [ask(notes)])
    url = f"/api/forms/{form['id']}"
    await ok(ada.post(url, json={}))
    assert (await listed(ada, table))[0]["title"] == "Join"
    await ok(ada.post(url, json={"title": "Renamed", "about": "Now", "thanks": "Done"}))
    await ok(ada.post(url, json={"open": False}))
    await ok(ada.post(url, json={"fields": [ask(status, "Pick one", required=True)]}))
    changed = (await listed(ada, table))[0]
    assert changed["title"] == "Renamed"
    assert changed["about"] == "Now"
    assert changed["thanks"] == "Done"
    assert changed["open"] is False
    assert changed["fields"] == [
        {"column": status, "label": "Pick one", "help": "", "required": True}
    ]


async def test_a_changed_field_list_must_ask_each_column_once(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes)])
    response = await ada.post(
        f"/api/forms/{form['id']}",
        json={"fields": [{"column": notes, "label": "Notes"}, {"column": notes, "label": "Again"}]},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Ask for each column once."


async def test_a_copy_keeps_the_fields_and_takes_a_suffix_and_no_link(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes, "Notes", required=True)], about="About")
    copy = (await ok(ada.post(f"/api/forms/{form['id']}/copy"))).json()
    assert copy["id"] != form["id"]
    assert copy["title"] == "Join copy"
    assert copy["about"] == "About"
    assert copy["fields"] == form["fields"]
    assert copy["shared"] is False
    long = await make(ada, table, [ask(notes)], title="x" * 200)
    longer = (await ok(ada.post(f"/api/forms/{long['id']}/copy"))).json()
    assert longer["title"] == "x" * 200


async def test_a_copy_of_a_closed_form_is_closed_and_keeps_its_limit(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes)], open=False)
    await ok(ada.post(f"/api/forms/{form['id']}/limit", json={"daily_limit": 7}))
    copy = (await ok(ada.post(f"/api/forms/{form['id']}/copy"))).json()
    assert copy["open"] is False
    assert copy["daily_limit"] == 7


async def test_a_table_holds_twenty_forms_with_copies_too(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    first = await make(ada, table, [ask(notes)])
    for _ in range(19):
        await ok(ada.post(f"/api/forms/{first['id']}/copy"))
    response = await ada.post(f"/api/forms/{first['id']}/copy")
    assert response.status_code == 409
    assert response.json()["detail"] == "A table holds 20 forms."


async def test_only_an_owner_sets_the_daily_limit_and_it_has_a_range(
    join: Join, app: FastAPI
) -> None:
    ada, team, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes)])
    url = f"/api/forms/{form['id']}/limit"
    bob = await join("bob")
    await add(app, team, "bob", "member")
    assert (await bob.post(url, json={"daily_limit": 5})).status_code == 403
    assert (await ada.post(url, json={"daily_limit": -1})).status_code == 422
    assert (await ada.post(url, json={"daily_limit": 100_001})).status_code == 422
    assert (await ada.post(url, json={"daily_limit": "many"})).status_code == 422
    await ok(ada.post(url, json={"daily_limit": 0}))
    assert (await listed(ada, table))[0]["daily_limit"] == 0
    await ok(ada.post(url, json={"daily_limit": 100_000}))
    assert (await listed(ada, table))[0]["daily_limit"] == 100_000


async def test_a_member_deletes_a_form_and_the_others_stay(join: Join, app: FastAPI) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes)])
    other = await make(ada, table, [ask(notes)], title="Other")
    await ok(ada.delete(f"/api/forms/{form['id']}"))
    assert [item["id"] for item in await listed(ada, table)] == [other["id"]]
    assert await stored(app, form["id"]) is None


async def test_every_role_on_every_form_route(
    app: FastAPI, join: Join, route: Route, who: str
) -> None:
    method, path, body_kind, lowest, done = route
    owner = await join("owner")
    team = await make_team(owner)
    clients = {"owner": owner, "unknown": owner}
    for name, role in (("member", "member"), ("viewer", "viewer"), ("outsider", None)):
        clients[name] = await join(name)
        if role is not None:
            await add(app, team, name, role)
    book = await make_book(owner, team)
    table = await first_table(app, book)
    column = await column_named(app, table, "Notes")
    form = await make(owner, table, [ask(column)])
    ids = {"table": table, "form": form["id"]}
    if who == "unknown":
        ids = {key: str(uuid4()) for key in ids}
    url = path.format(**ids)

    response = await clients[who].request(method, url, json=body_for(body_kind, column))

    if who in ("outsider", "unknown"):
        assert response.status_code == 404, response.text
    elif RANK[who] < RANK[lowest]:
        assert response.status_code == 403, response.text
    else:
        assert response.status_code == done, response.text


async def test_the_form_routes_are_refused_to_a_visitor_with_no_account(
    client: AsyncClient,
) -> None:
    for method, path in (
        ("GET", f"/api/tables/{uuid4()}/forms"),
        ("POST", f"/api/tables/{uuid4()}/forms"),
        ("POST", f"/api/forms/{uuid4()}"),
        ("DELETE", f"/api/forms/{uuid4()}"),
    ):
        response = await client.request(method, path, json={"title": "x", "fields": []})
        assert response.status_code == 401, path


async def test_a_column_a_form_asks_for_cannot_be_removed_and_is_named(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    await make(ada, table, [ask(status)], title="Status only")
    await make(ada, table, [ask(notes)], title="Join")
    response = await ada.delete(f"/api/columns/{notes}")
    assert response.status_code == 409
    assert response.json()["detail"] == 'The form "Join" uses this column.'
    assert await column_kind(app, notes) == "long_text"


async def test_a_column_no_form_asks_for_is_removed(join: Join, app: FastAPI) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    await make(ada, table, [ask(notes)])
    await ok(ada.delete(f"/api/columns/{status}"))
    titles = [column["title"] for column in (await shown(ada, book))["tables"][0]["columns"]]
    assert titles == ["Name", "Notes"]


async def test_a_kind_change_a_form_cannot_take_is_refused_even_as_a_dry_run(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await make(ada, table, [ask(notes)])
    url = f"/api/columns/{notes}"
    for query in ("?dry=true", ""):
        response = await ada.post(url + query, json={"kind": "person"})
        assert response.status_code == 409, query
        assert response.json()["detail"] == 'The form "Join" uses this column.'
    assert await column_kind(app, notes) == "long_text"


async def test_a_kind_change_a_form_can_take_goes_through_and_a_dry_run_counts_it(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await make(ada, table, [ask(notes)])
    url = f"/api/columns/{notes}"
    dry = await ok(ada.post(f"{url}?dry=true", json={"kind": "text"}))
    assert dry.json() == {"lost": 0}
    assert await column_kind(app, notes) == "long_text"
    await ok(ada.post(url, json={"kind": "text"}))
    assert await column_kind(app, notes) == "text"


async def test_a_column_change_that_keeps_its_kind_is_not_refused_by_a_form(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await make(ada, table, [ask(notes)])
    await ok(ada.post(f"/api/columns/{notes}", json={"title": "Remarks"}))
    assert (await listed(ada, table))[0]["fields"][0]["column"] == notes


async def test_a_new_form_tells_the_team_with_kind_book(join: Join, app: FastAPI) -> None:
    platform = use(app, Silent())
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    platform.sent.clear()
    await make(ada, table, [ask(notes)])
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]

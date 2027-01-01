"""Form apps made in the team's book "Form answers": one table and one form each, listed with the
count of their answers, read by the team only, and off until FORMS_ENABLED is true."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select, update
from test_tables_books import first_table, make_book, ok
from test_tables_templates import keep, make_from
from test_teams import Join, add, make_team

from app.config import Settings
from app.main import create_app
from app.models import Book, BookTable, FormCount, TableColumn, TableForm, TableRow
from app.tables.form_rules import DAILY_LIMIT
from app.usage import today

FORM_BOOK = "Form answers"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


async def make_app(client: AsyncClient, team: str, title: str = "Sign up") -> dict[str, object]:
    response = await client.post(f"/api/teams/{team}/form-apps", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()


async def books_titled(client: AsyncClient, team: str, title: str) -> list[dict[str, object]]:
    listed = (await ok(client.get(f"/api/teams/{team}/books"))).json()
    return [book for book in listed if book["title"] == title]


async def test_a_form_app_is_a_table_and_a_form_in_the_form_answers_book(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    assert made["open"] is True
    assert made["shared"] is False
    assert made["answers"] == 0
    assert made["last_answer"] is None
    assert made["role"] == "owner"
    books = await books_titled(ada, team, FORM_BOOK)
    assert len(books) == 1
    assert made["book_id"] == books[0]["id"]
    async with app.state.sessions() as session:
        table = await session.get(BookTable, UUID(str(made["table_id"])))
        form = await session.get(TableForm, UUID(str(made["id"])))
        names = list(
            await session.scalars(
                select(TableColumn).where(TableColumn.table_id == UUID(str(made["table_id"])))
            )
        )
    assert table is not None and str(table.book_id) == books[0]["id"]
    assert table.title == "Sign up"
    assert form is not None and form.table_id == table.id
    assert form.fields == [] and form.daily_limit == DAILY_LIMIT and form.open
    assert [column.title for column in names] == ["Answer"]


async def test_a_second_form_app_goes_into_the_same_book(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await make_app(ada, team, "One")
    second = await make_app(ada, team, "Two")
    assert first["id"] != second["id"]
    assert len(await books_titled(ada, team, FORM_BOOK)) == 1


async def test_the_form_answers_book_is_made_again_when_the_old_one_is_archived(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await make_app(ada, team, "One")
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Book).where(Book.title == FORM_BOOK).values(archived_at=Book.created_at)
        )
    await make_app(ada, team, "Two")
    assert len(await books_titled(ada, team, FORM_BOOK)) == 2


async def test_the_list_shows_form_apps_oldest_first_with_their_answers(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await make_app(ada, team, "One")
    second = await make_app(ada, team, "Two")
    async with app.state.sessions.begin() as session:
        session.add(TableRow(table_id=UUID(str(second["table_id"])), cells={}, position=1))
    listed = (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()
    assert [item["id"] for item in listed] == [first["id"], second["id"]]
    assert [item["answers"] for item in listed] == [0, 1]
    assert [item["book_id"] for item in listed] == [first["book_id"], second["book_id"]]
    assert [item["role"] for item in listed] == ["owner", "owner"]
    assert listed[0]["last_answer"] is None
    assert listed[1]["last_answer"] is not None


async def test_a_plain_form_is_not_listed_as_a_form_app(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    async with app.state.sessions() as session:
        name = await session.scalar(
            select(TableColumn).where(TableColumn.table_id == UUID(table)).limit(1)
        )
    assert name is not None
    plain = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={"title": "Plain", "fields": [{"column": str(name.id), "label": "Name"}]},
        )
    )
    assert (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json() == []
    assert (await ada.get(f"/api/form-apps/{plain.json()['id']}")).status_code == 404


async def test_one_form_app_is_read_by_the_team_only(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    made = await make_app(ada, team)
    shown = (await ok(bob.get(f"/api/form-apps/{made['id']}"))).json()
    assert shown["title"] == "Sign up"
    assert shown["book_id"] == made["book_id"]
    assert shown["role"] == "viewer"
    assert (await bob.get(f"/api/form-apps/{uuid4()}")).status_code == 404
    outsider = await join("eve")
    assert (await outsider.get(f"/api/form-apps/{made['id']}")).status_code == 404
    assert (await outsider.get(f"/api/teams/{team}/form-apps")).status_code == 404


async def test_a_viewer_cannot_make_a_form_app(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    response = await bob.post(f"/api/teams/{team}/form-apps", json={"title": "Sign up"})
    assert response.status_code == 403
    stranger = await join("eve")
    response = await stranger.post(f"/api/teams/{team}/form-apps", json={"title": "Sign up"})
    assert response.status_code == 404


@pytest.mark.parametrize("title", ["", "   ", "Bad\x00title"])
async def test_a_form_app_title_must_be_readable(join: Join, title: str) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post(f"/api/teams/{team}/form-apps", json={"title": title})
    assert response.status_code == 422


async def test_a_team_holds_a_limited_number_of_books_even_for_the_form_book(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    async with app.state.sessions.begin() as session:
        session.add_all(
            Book(team_id=UUID(team), title=f"Book {number}", colour="blue") for number in range(100)
        )
    response = await ada.post(f"/api/teams/{team}/form-apps", json={"title": "Sign up"})
    assert response.status_code == 409
    assert response.json()["detail"] == "A team holds 100 books."


async def test_a_book_holds_a_limited_number_of_tables(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await make_app(ada, team)
    book = (await books_titled(ada, team, FORM_BOOK))[0]
    async with app.state.sessions.begin() as session:
        session.add_all(
            BookTable(book_id=UUID(str(book["id"])), title=f"Extra {number}", position=number)
            for number in range(49)
        )
    response = await ada.post(f"/api/teams/{team}/form-apps", json={"title": "Too many"})
    assert response.status_code == 409
    assert response.json()["detail"] == "A book holds 50 tables."


async def test_the_form_app_routes_are_off_until_forms_are_turned_on(settings: Settings) -> None:
    for enabled in (False, True):
        settings.forms_enabled = enabled
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
        ):
            response = await client.get(f"/api/form-apps/{uuid4()}")
            assert response.status_code == (401 if enabled else 404)
            config = (await client.get("/api/config")).json()
            assert config["forms_app"] is enabled


def test_form_apps_need_tables() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    on = {"_env_file": None, "database_url": url, "forms_enabled": True}
    with pytest.raises(ValidationError, match="TABLES_ENABLED"):
        Settings(**on)  # pyright: ignore[reportCallIssue]
    assert Settings(**on, tables_enabled=True, form_key=SecretStr("k")).forms_enabled  # pyright: ignore[reportCallIssue]


async def test_the_list_counts_the_answers_of_this_team_only(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    other = await make_team(bob)
    mine = await make_app(ada, team, "Mine")
    theirs = await make_app(bob, other, "Theirs")
    async with app.state.sessions.begin() as session:
        session.add(TableRow(table_id=UUID(str(mine["table_id"])), cells={}, position=1))
        session.add(TableRow(table_id=UUID(str(theirs["table_id"])), cells={}, position=1))
        session.add(TableRow(table_id=UUID(str(theirs["table_id"])), cells={}, position=2))
    listed = (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()
    assert [(item["title"], item["answers"]) for item in listed] == [("Mine", 1)]


async def test_a_form_in_an_archived_book_is_not_listed(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Book).where(Book.team_id == UUID(team)).values(archived_at=func.now())
        )
    assert (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json() == []
    assert (await ada.get(f"/api/form-apps/{made['id']}")).status_code == 200


async def test_the_list_says_why_a_form_app_is_closed(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    url = f"/api/form-apps/{made['id']}"

    def listed_closure(listed: list[dict[str, object]]) -> tuple[object, object]:
        [item] = listed
        return item["open"], item["closed_by"]

    assert listed_closure((await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()) == (
        True,
        None,
    )
    await ok(ada.post(f"{url}/open", json={"open": False}))
    listed = (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()
    assert listed_closure(listed) == (False, "hand")
    assert (await ok(ada.get(url))).json()["closed_by"] == "hand"
    await ok(ada.post(f"{url}/open", json={"open": True}))
    later = {"pages": [{"key": "first", "questions": []}], "opens_at": "2999-01-01T00:00:00+00:00"}
    await ok(ada.post(f"{url}/design", json={"design": later}))
    assert (await ok(ada.get(url))).json()["closed_by"] == "time"
    over = {"pages": [{"key": "first", "questions": []}], "closes_at": "2000-01-01T00:00:00+00:00"}
    await ok(ada.post(f"{url}/design", json={"design": over}))
    assert (await ok(ada.get(url))).json()["closed_by"] == "time"
    full = {"pages": [{"key": "first", "questions": []}], "most_answers": 2}
    await ok(ada.post(f"{url}/design", json={"design": full}))
    assert (await ok(ada.get(url))).json()["closed_by"] is None
    async with app.state.sessions.begin() as session:
        session.add(
            FormCount(
                form_id=UUID(str(made["id"])), day=today(), event="answer", question="", count=2
            )
        )
    shown = (await ok(ada.get(url))).json()
    assert (shown["open"], shown["closed_by"]) == (False, "number")
    assert (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()[0]["closed_by"] == "number"


async def test_the_plain_form_routes_refuse_a_form_app(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    changed = await ada.post(f"/api/forms/{made['id']}", json={"title": "Plain now"})
    assert changed.status_code == 409
    assert changed.json()["detail"] == "A form app is changed with its own routes."
    copied = await ada.post(f"/api/forms/{made['id']}/copy")
    assert copied.status_code == 409
    assert copied.json()["detail"] == "A form app is changed with its own routes."


async def stored_form(app: FastAPI, table: str) -> TableForm:
    async with app.state.sessions() as session:
        form = await session.scalar(select(TableForm).where(TableForm.table_id == UUID(table)))
    assert form is not None
    return form


async def test_a_copy_of_a_form_app_has_its_own_table_design_and_no_answers(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    design = {
        "pages": [
            {
                "key": "first",
                "title": "",
                "text": "",
                "questions": [
                    {
                        "key": "colour",
                        "kind": "choice",
                        "label": "Colour",
                        "choices": [{"name": "Red", "colour": "red"}],
                    },
                    {
                        "key": "why",
                        "kind": "text",
                        "label": "Why",
                        "show_when": {"question": "colour", "op": "is", "value": "Red"},
                    },
                ],
            }
        ]
    }
    await ok(ada.post(f"/api/form-apps/{made['id']}/design", json={"design": design}))
    async with app.state.sessions.begin() as session:
        session.add(TableRow(table_id=UUID(str(made["table_id"])), cells={}, position=1))
    copied = (await ok(ada.post(f"/api/form-apps/{made['id']}/copy"))).json()
    assert copied["table_id"] != made["table_id"]
    assert (copied["title"], copied["answers"], copied["shared"]) == ("Sign up copy", 0, False)
    assert (copied["book_id"], copied["role"]) == (made["book_id"], "owner")
    original = await stored_form(app, str(made["table_id"]))
    copy = await stored_form(app, copied["table_id"])
    assert copy.id != original.id and copy.token_hash is None
    async with app.state.sessions() as session:
        columns = {
            column.title: column
            for column in await session.scalars(
                select(TableColumn).where(TableColumn.table_id == UUID(copied["table_id"]))
            )
        }
    colour = copy.design["pages"][0]["questions"][0]
    assert colour["column"] == str(columns["Colour"].id)
    assert colour["column"] != original.design["pages"][0]["questions"][0]["column"]
    choice = str(columns["Colour"].options["choices"][0]["id"])
    assert copy.design["pages"][0]["questions"][1]["show_when"]["value"] == choice
    assert copy.fields[0]["column"] == str(columns["Colour"].id)
    assert (await ok(ada.get(f"/api/form-apps/{copied['id']}/results"))).json()["counts"][
        "answers"
    ] == 0


async def test_a_copy_of_a_form_app_needs_room_in_its_book(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    book = (await books_titled(ada, team, FORM_BOOK))[0]
    async with app.state.sessions.begin() as session:
        session.add_all(
            BookTable(book_id=UUID(str(book["id"])), title=f"Extra {number}", position=number)
            for number in range(49)
        )
    response = await ada.post(f"/api/form-apps/{made['id']}/copy")
    assert response.status_code == 409
    assert response.json()["detail"] == "A book holds 50 tables."


async def test_a_book_copy_keeps_the_design_of_its_form_apps(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    design = {
        "pages": [
            {
                "key": "first",
                "title": "",
                "text": "",
                "questions": [
                    {
                        "key": "colour",
                        "kind": "choice",
                        "label": "Colour",
                        "choices": [{"name": "Red", "colour": "red"}],
                    },
                    {
                        "key": "why",
                        "kind": "text",
                        "label": "Why",
                        "show_when": {"question": "colour", "op": "is", "value": "Red"},
                    },
                ],
            }
        ]
    }
    await ok(ada.post(f"/api/form-apps/{made['id']}/design", json={"design": design}))
    form_book = (await books_titled(ada, team, FORM_BOOK))[0]["id"]
    template = await keep(ada, str(form_book))
    listed = (await ok(ada.get(f"/api/teams/{team}/form-apps"))).json()
    assert [item["id"] for item in listed] == [made["id"]]
    copied = await make_from(ada, team, template, "Copy")
    async with app.state.sessions() as session:
        copy = await session.scalar(
            select(TableForm)
            .join(BookTable, BookTable.id == TableForm.table_id)
            .where(BookTable.book_id == UUID(copied["id"]))
        )
    assert copy is not None
    async with app.state.sessions() as session:
        columns = {
            column.title: column
            for column in await session.scalars(
                select(TableColumn).where(TableColumn.table_id == copy.table_id)
            )
        }
    assert copy.design["pages"][0]["questions"][0]["column"] == str(columns["Colour"].id)
    assert copy.design["pages"][0]["questions"][1]["show_when"]["value"] == str(
        columns["Colour"].options["choices"][0]["id"]
    )

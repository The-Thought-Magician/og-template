"""Files in a file cell of a row: attached, downloaded and detached as on cards, by whom."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from live_fake import Silent, use
from sqlalchemy import select
from test_boards import upload
from test_files import FakeStorage, use_rustfs
from test_tables_books import make_book, ok
from test_tables_rows import add_rows, new_column, new_table
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import TableRow
from app.tables import row_files

NOT_A_FILE = "Pick a file column of this row's table."
NO_FILE = "That file does not exist."


@pytest.fixture
def storage(app: FastAPI) -> FakeStorage:
    app.state.storage = FakeStorage()
    return app.state.storage


pytestmark = pytest.mark.usefixtures("storage")


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.tables_enabled = True
    settings.storage_provider = "rustfs"
    return settings


async def docs_row(ada: AsyncClient, team: str, app: FastAPI) -> tuple[str, str, str]:
    """A book with a table, a file column and one row. Returns the row, the column and the book."""
    book = await make_book(ada, team)
    table = await new_table(ada, book, "Docs")
    column = (await new_column(ada, table, "Files", "file"))["id"]
    row = (await add_rows(ada, table, [{"cells": {}}])).json()[0]["id"]
    return row, column, book


async def test_files_are_attached_downloaded_and_detached_on_a_row(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    url = f"/api/rows/{row}/files/{column}"
    await ok(ada.post(url, json={"file_id": file}))
    await ok(ada.post(url, json={"file_id": file}))
    cell = (await ok(ada.get(f"/api/rows/{row}"))).json()["cells"][column]
    assert cell == [{"id": file, "name": "notes.txt"}]
    link = (await ok(bob.get(f"{url}/{file}/download"))).json()
    assert set(link) == {"url"}
    await ok(ada.delete(f"{url}/{file}"))
    assert (await ada.get(f"/api/rows/{row}")).json()["cells"][column] == []
    assert (await ada.delete(f"{url}/{file}")).status_code == 404


async def test_a_deleted_file_leaves_the_row(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    await ok(ada.post(f"/api/rows/{row}/files/{column}", json={"file_id": file}))
    await ok(ada.delete(f"/api/files/{file}"))
    assert (await ada.get(f"/api/rows/{row}")).json()["cells"][column] == []


async def test_only_own_ready_files_of_this_rows_file_column_attach(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    row, column, book = await docs_row(ada, team, app)
    name = (await ok(ada.get(f"/api/rows/{row}"))).json()["cells"]
    text_column = next(key for key in name if key != column)
    file = await upload(app, ada)
    other_table = await new_table(ada, book, "Other")
    other_column = (await new_column(ada, other_table, "Files", "file"))["id"]
    theirs = await upload(app, bob)
    pending = (
        await ok(ada.post("/api/files", json={"name": "a", "size": 1, "type": "text/plain"}))
    ).json()
    for target, file_id in ((text_column, file), (other_column, file)):
        response = await ada.post(f"/api/rows/{row}/files/{target}", json={"file_id": file_id})
        assert (response.status_code, response.json()) == (422, {"detail": NOT_A_FILE})
    for bad in (theirs, pending["file"]["id"], str(uuid4())):
        response = await ada.post(f"/api/rows/{row}/files/{column}", json={"file_id": bad})
        assert (response.status_code, response.json()) == (422, {"detail": NO_FILE}), bad


async def test_a_cell_holds_a_limited_number_of_files(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(row_files, "FILES_PER_CELL", 2)
    ada = await join("ada")
    team = await make_team(ada)
    row, column, _ = await docs_row(ada, team, app)
    url = f"/api/rows/{row}/files/{column}"
    for _ in range(2):
        await ok(ada.post(url, json={"file_id": await upload(app, ada)}))
    response = await ada.post(url, json={"file_id": await upload(app, ada)})
    assert (response.status_code, response.json()) == (409, {"detail": "A cell holds 2 files."})


async def test_every_role_on_the_file_routes(app: FastAPI, join: Join) -> None:
    ada, bob, eve = await join("ada"), await join("bob"), await join("eve")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    url = f"/api/rows/{row}/files/{column}"
    await ok(ada.post(url, json={"file_id": file}))
    assert (await bob.post(url, json={"file_id": file})).status_code == 403
    assert (await bob.delete(f"{url}/{file}")).status_code == 403
    assert (await bob.get(f"{url}/{file}/download")).status_code == 200
    for response in (
        await eve.post(url, json={"file_id": file}),
        await eve.get(f"{url}/{file}/download"),
        await eve.delete(f"{url}/{file}"),
    ):
        assert response.status_code == 404
    stranger = await ada.get(f"{url}/{uuid4()}/download")
    assert stranger.status_code == 404


async def test_a_deleted_file_leaves_the_row_and_tells_its_book(app: FastAPI, join: Join) -> None:
    platform = use(app, Silent())
    ada = await join("ada")
    team = await make_team(ada)
    row, column, book = await docs_row(ada, team, app)
    file = await upload(app, ada)
    await ok(ada.post(f"/api/rows/{row}/files/{column}", json={"file_id": file}))
    platform.sent.clear()
    await ok(ada.delete(f"/api/files/{file}"))
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert (channel, "changed", {"kind": "book", "id": book}) in platform.sent


async def test_a_file_column_filters_by_empty_and_not_empty(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    await ok(ada.post(f"/api/rows/{row}/files/{column}", json={"file_id": file}))
    query = f"/api/tables/{await first_table_of(app, row)}/query"
    held = {"filter": {"column": column, "op": "not_empty"}}
    empty = {"filter": {"column": column, "op": "empty"}}
    assert len((await ok(ada.post(query, json=held))).json()["rows"]) == 1
    assert (await ok(ada.post(query, json=empty))).json()["rows"] == []


async def first_table_of(app: FastAPI, row: str) -> str:
    from sqlalchemy import select

    from app.models import TableRow

    async with app.state.sessions() as session:
        return str(await session.scalar(select(TableRow.table_id).where(TableRow.id == row)))


async def test_attaching_and_detaching_a_file_sets_the_row_updated_at(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    url = f"/api/rows/{row}/files/{column}"

    async def stamp() -> str:
        async with app.state.sessions() as session:
            found = await session.scalar(select(TableRow.updated_at).where(TableRow.id == row))
        assert found is not None
        return found.isoformat()

    before = await stamp()
    await ok(ada.post(url, json={"file_id": file}))
    attached = await stamp()
    await ok(ada.delete(f"{url}/{file}"))
    assert before < attached < await stamp()


async def test_attaching_and_detaching_a_file_writes_history(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    row, column, _ = await docs_row(ada, team, app)
    file = await upload(app, ada)
    url = f"/api/rows/{row}/files/{column}"
    await ok(ada.post(url, json={"file_id": file}))
    await ok(ada.post(url, json={"file_id": file}))
    await ok(ada.delete(f"{url}/{file}"))
    changes = (await ok(ada.get(f"/api/rows/{row}/history"))).json()
    assert len(changes) == 2
    newest, oldest = changes[0]["cells"][0], changes[1]["cells"][0]
    assert oldest["new"] == {"names": ["notes.txt"], "count": 1}
    assert newest["new"] == {"names": [], "count": 0}

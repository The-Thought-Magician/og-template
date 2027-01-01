"""Files a visitor sends with a form app: the upload address, the check of the bytes that arrive,
the answer that takes them, the storage limit of the owner, the limits of each address and each
form, and the clean-up of files that no answer takes."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select
from test_files import FakeStorage, use_rustfs
from test_tables_books import first_table, make_book, ok
from test_teams import Join, make_team, user_id

from app.config import Settings
from app.files import clean
from app.forms_app.uploads import FULL, NOT_THAT_KIND, NOT_THE_FILE, starts_as
from app.models import File, FormUpload, RowFile, TableColumn, TableRow
from app.platforms.storage import Info
from app.usage import today

PDF = b"%PDF-1.4 test"
DOCS = {"key": "docs", "kind": "file", "label": "Docs"}
NAME = {"key": "name", "kind": "text", "label": "Name"}
MORE = {"key": "more", "kind": "file", "label": "More"}
NOT_SENT = "That file was not sent for this question, or it was already used."
SHAPE = "Send each file with its id and its secret."


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    settings.storage_provider = "rustfs"
    return settings


class Served:
    """What the storage serves for a download: its bytes, or a failure."""

    def __init__(self) -> None:
        self.body = PDF
        self.status = 206
        self.fail = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("storage is down", request=request)
        return httpx.Response(self.status, content=self.body)


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def served(app: FastAPI, storage: FakeStorage) -> Served:
    served = Served()
    app.state.storage = storage
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(served.handle))
    return served


def design_with(*questions: dict[str, Any]) -> dict[str, Any]:
    return {"pages": [{"key": "first", "title": "", "text": "", "questions": list(questions)}]}


class Form:
    """A form app with its link, made by Ada for the tests of one visitor."""

    def __init__(
        self, client: AsyncClient, app_id: str, table: str, token: str, team: str = ""
    ) -> None:
        self.client = client
        self.app_id = app_id
        self.table = table
        self.token = token
        self.team = team


async def setup(join: Join, app: FastAPI, design: dict[str, Any]) -> Form:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    await ok(ada.post(f"/api/form-apps/{made['id']}/design", json={"design": design}))
    link = (await ok(ada.post(f"/api/forms/{made['id']}/share"))).json()["link"]
    return Form(ada, made["id"], made["table_id"], link.split("#token=")[1], team)


async def columns_by_title(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def start(
    form: Form,
    question: str = "docs",
    size: int = len(PDF),
    type_: str = "application/pdf",
    name: str = "spec.pdf",
) -> Response:
    body = {
        "token": form.token,
        "question": question,
        "name": name,
        "size": size,
        "type": type_,
    }
    return await form.client.post("/api/forms/file", json=body)


async def sent_file(
    form: Form,
    app: FastAPI,
    storage: FakeStorage,
    question: str = "docs",
    name: str = "spec.pdf",
) -> dict[str, Any]:
    """Starts an upload, and puts the bytes where the storage has them."""
    made = (await ok(start(form, question=question, name=name))).json()
    async with app.state.sessions() as session:
        row = await session.get(File, UUID(made["id"]))
    assert row is not None
    storage.objects[row.key] = Info(row.size, row.content_type)
    return made


async def finish(form: Form, made: dict[str, Any], secret: str | None = None) -> Response:
    body = {"token": form.token, "id": made["id"], "secret": secret or made["secret"]}
    return await form.client.post("/api/forms/file/finish", json=body)


async def answer(form: Form, cells: dict[str, Any]) -> Response:
    return await form.client.post("/api/forms/send", json={"token": form.token, "cells": cells})


async def rows_of(app: FastAPI, table: str) -> list[TableRow]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(TableRow).where(TableRow.table_id == UUID(table)))
        return list(found)


async def file_row(app: FastAPI, file_id: str) -> File:
    async with app.state.sessions() as session:
        row = await session.get(File, UUID(file_id))
    assert row is not None
    return row


async def test_a_pdf_a_visitor_sends_is_kept_by_the_answer_that_names_it(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS, NAME))
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    columns = await columns_by_title(app, form.table)
    cells: dict[str, Any] = {
        str(columns["Docs"].id): [{"id": made["id"], "secret": made["secret"]}],
        str(columns["Name"].id): "Ada",
    }
    sent = await answer(form, cells)
    assert sent.status_code == 201, sent.text
    [row] = await rows_of(app, form.table)
    assert row.cells[str(columns["Docs"].id)] == [made["id"]]
    async with app.state.sessions() as session:
        links = await session.scalars(select(RowFile).where(RowFile.row_id == row.id))
        assert [link.file_id for link in links] == [UUID(made["id"])]
        waiting = await session.scalar(select(func.count()).select_from(FormUpload))
    assert waiting == 0
    url = f"/api/rows/{row.id}/files/{columns['Docs'].id}/{made['id']}/download"
    assert (await ok(form.client.get(url))).json()["url"].startswith("https://storage.test/")


async def test_only_a_file_question_takes_a_file_and_only_a_real_form_app(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS, NAME))
    assert (await start(Form(form.client, "", "", "not-a-link"))).status_code == 404
    assert (await start(form, type_="text/html")).status_code == 422
    assert (await start(form, question="name")).status_code == 422
    assert (await start(form, question="nowhere")).status_code == 422
    assert (await start(form, size=10 * 1024 * 1024 + 1)).status_code == 422


async def test_a_plain_form_takes_no_files(join: Join, app: FastAPI, storage: FakeStorage) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    name = (await columns_by_title(app, table))["Name"].id
    fields = [{"column": str(name), "label": "Name"}]
    plain = await ok(
        ada.post(f"/api/tables/{table}/forms", json={"title": "Plain", "fields": fields})
    )
    link = (await ok(ada.post(f"/api/forms/{plain.json()['id']}/share"))).json()["link"]
    form = Form(ada, "", table, link.split("#token=")[1])
    assert (await start(form)).status_code == 404


async def test_uploads_are_limited_a_minute_per_address(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    for _ in range(10):
        assert (await start(form)).status_code == 201
    over = await start(form)
    assert over.status_code == 429
    assert over.json()["detail"] == "You sent files too fast. Try again in a minute."


async def test_a_form_takes_200_uploads_a_day(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = UUID(form.app_id)
    async with app.state.sessions.begin() as session:
        for _ in range(200):
            file_id = uuid4()
            session.add(
                File(
                    id=file_id,
                    user_id=await user_id(app, "ada"),
                    key=f"files/{file_id}",
                    name="old.pdf",
                    content_type="application/pdf",
                    size=1,
                    state="deleted",
                )
            )
            await session.flush()
            session.add(
                FormUpload(
                    file_id=file_id,
                    form_id=made,
                    question="docs",
                    secret_hash="x",
                    day=today(),
                )
            )
    response = await start(form)
    assert response.status_code == 409
    assert response.json()["detail"] == FULL


async def test_a_full_storage_of_the_owner_refuses_a_file(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served, settings: Settings
) -> None:
    form = await setup(join, app, design_with(DOCS))
    settings.user_max_bytes = 1
    response = await start(form)
    assert response.status_code == 409
    assert response.json()["detail"] == FULL


async def test_a_file_must_arrive_as_it_was_sent(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = (await ok(start(form, size=4))).json()
    assert (await finish(form, made)).status_code == 409
    row = await file_row(app, made["id"])
    storage.objects[row.key] = Info(9, "application/pdf")
    mismatch = await finish(form, made)
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"] == NOT_THE_FILE
    assert (await file_row(app, made["id"])).state == "deleted"


async def test_a_file_whose_first_bytes_are_not_its_kind_is_removed(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    served.body = b"<html>"
    made = await sent_file(form, app, storage)
    response = await finish(form, made)
    assert response.status_code == 400
    assert response.json()["detail"] == NOT_THAT_KIND


async def test_a_storage_that_does_not_answer_the_download_is_a_502(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage)
    served.fail = True
    assert (await finish(form, made)).status_code == 502
    served.fail = False
    served.status = 500
    assert (await finish(form, made)).status_code == 502


async def test_a_finished_upload_is_finished_again_without_a_change(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    assert (await finish(form, made)).status_code == 204


async def test_a_finish_needs_a_link_that_is_open(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage)
    unknown = Form(form.client, form.app_id, form.table, "not-a-link")
    assert (await finish(unknown, made)).status_code == 404


async def test_a_finish_needs_the_secret_the_upload_gave(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage)
    assert (await finish(form, made, secret="not the secret")).status_code == 404
    unknown = {**made, "id": str(uuid4())}
    assert (await finish(form, unknown)).status_code == 404
    async with app.state.sessions.begin() as session:
        row = await session.get(File, UUID(made["id"]))
        assert row is not None
        row.state = "deleted"
    assert (await finish(form, made)).status_code == 404


async def test_a_finish_of_a_file_the_storage_does_not_have_waits(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = (await ok(start(form))).json()
    assert (await finish(form, made)).status_code == 409
    storage.failing = True
    assert (await finish(form, made)).status_code == 502


async def test_an_answer_names_only_files_sent_for_that_question_with_their_secret(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS, MORE))
    columns = await columns_by_title(app, form.table)
    docs = str(columns["Docs"].id)
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    good = {"id": made["id"], "secret": made["secret"]}

    async def refused(value: object) -> object:
        response = await answer(form, {docs: value})
        assert response.status_code == 422, response.text
        return response.json()["detail"]

    assert await refused("not a list") == f"Docs: {SHAPE}"
    assert await refused([{"id": made["id"]}]) == f"Docs: {SHAPE}"
    assert await refused([{"id": 4, "secret": "x"}]) == f"Docs: {SHAPE}"
    assert await refused([{"id": "not-an-id", "secret": made["secret"]}]) == f"Docs: {NOT_SENT}"
    assert await refused([{**good, "secret": "wrong"}]) == f"Docs: {NOT_SENT}"
    assert await refused([good, good]) == "Docs: Send each file once."
    assert await refused([good] * 6) == "Docs: A question takes at most 5 files."
    assert (await answer(form, {docs: [good]})).status_code == 201
    assert await refused([good]) == f"Docs: {NOT_SENT}"


async def test_a_required_file_question_needs_a_file(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with({**DOCS, "required": True}))
    docs = str((await columns_by_title(app, form.table))["Docs"].id)
    response = await answer(form, {docs: []})
    assert response.status_code == 422
    assert response.json()["detail"] == "Docs is required."


async def test_a_file_sent_to_another_form_is_not_taken(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    other = (
        await ok(form.client.post(f"/api/teams/{form.team}/form-apps", json={"title": "Other"}))
    ).json()
    await ok(
        form.client.post(f"/api/form-apps/{other['id']}/design", json={"design": design_with(DOCS)})
    )
    other_link = (await ok(form.client.post(f"/api/forms/{other['id']}/share"))).json()["link"]
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    columns = await columns_by_title(app, other["table_id"])
    cells = {str(columns["Docs"].id): [{"id": made["id"], "secret": made["secret"]}]}
    response = await answer(
        Form(form.client, "", other["table_id"], other_link.split("#token=")[1]), cells
    )
    assert response.status_code == 422
    assert response.json()["detail"] == f"Docs: {NOT_SENT}"


async def test_a_file_sent_for_another_question_is_not_taken(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS, MORE))
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    columns = await columns_by_title(app, form.table)
    cells = {str(columns["More"].id): [{"id": made["id"], "secret": made["secret"]}]}
    response = await answer(form, cells)
    assert response.status_code == 422
    assert response.json()["detail"] == f"More: {NOT_SENT}"


async def test_an_answer_without_a_file_column_keeps_its_cells(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS, NAME))
    columns = await columns_by_title(app, form.table)
    sent = await answer(form, {str(columns["Name"].id): "Ada"})
    assert sent.status_code == 201
    [row] = await rows_of(app, form.table)
    assert row.cells == {str(columns["Name"].id): "Ada", str(columns["Answer"].id): "Ada"}


async def owner_file_count(app: FastAPI, user: UUID) -> int:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(func.count()).where(File.user_id == user, File.state != "deleted")
        )
    return int(found or 0)


async def test_a_file_no_answer_took_is_removed_a_day_after_it_was_sent(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage)
    assert (await finish(form, made)).status_code == 204
    owner = await user_id(app, "ada")
    assert await owner_file_count(app, owner) == 1
    assert await clean(app.state.sessions, storage) == 0
    assert await owner_file_count(app, owner) == 1
    async with app.state.sessions.begin() as session:
        row = await session.get(File, UUID(made["id"]))
        assert row is not None
        row.created_at = datetime.now(UTC) - timedelta(days=2)
    assert await clean(app.state.sessions, storage) == 0
    assert await owner_file_count(app, owner) == 0


@pytest.mark.parametrize(
    ("content_type", "head", "fits"),
    [
        ("application/pdf", b"%PDF-1.7", True),
        ("application/pdf", b"<html>", False),
        ("image/png", b"\x89PNG\r\n\x1a\n", True),
        ("image/png", b"GIF89a", False),
        ("image/jpeg", b"\xff\xd8\xff\xe0", True),
        ("image/webp", b"RIFF\x00\x00\x00\x00WEBP", True),
        ("image/webp", b"RIFF\x00\x00\x00\x00WAVE", False),
        ("text/plain", b"hello", True),
        ("text/csv", b"a\x00b", False),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK\x03\x04",
            True,
        ),
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", b"PK\x03\x04", True),
        ("text/html", b"<html>", False),
    ],
)
def test_the_first_bytes_fit_the_kind_they_were_sent_as(
    content_type: str, head: bytes, fits: bool
) -> None:
    assert starts_as(content_type, head) is fits


async def test_a_sent_file_is_kept_as_the_file_it_is(
    join: Join, app: FastAPI, storage: FakeStorage, served: Served
) -> None:
    form = await setup(join, app, design_with(DOCS))
    made = await sent_file(form, app, storage, name="my cv.pdf")
    row = await file_row(app, made["id"])
    assert (row.name, row.content_type, row.state) == ("my cv.pdf", "application/pdf", "pending")

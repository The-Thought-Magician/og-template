import asyncio
import logging
import runpy
from collections.abc import AsyncIterator, Coroutine
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, func, select, update

from app import files
from app.config import Settings
from app.main import create_app
from app.models import File, User
from app.platforms import PlatformError
from app.platforms.storage import Info, Upload

MB = 1024 * 1024


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, Info] = {}
        self.failing = False

    def check(self) -> None:
        if self.failing:
            raise PlatformError("Fake", 500)

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        self.check()
        url = f"https://storage.test/{key}?signature=secret"
        return Upload(url, {"Content-Type": content_type})

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        self.check()
        return f"https://storage.test/{key}?name={name}&signature=secret"

    async def info(self, key: str) -> Info | None:
        self.check()
        return self.objects.get(key)

    async def delete(self, key: str) -> None:
        self.check()
        self.objects.pop(key, None)

    async def keys(self, prefix: str) -> list[str]:
        return [key for key in self.objects if key.startswith(prefix)]


def use_rustfs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setenv("S3_BUCKET", "test-bucket")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "test-secret")


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    settings.file_max_bytes = 10 * MB
    settings.user_max_bytes = 25 * MB
    settings.user_max_files = 4
    return settings


@pytest.fixture
def storage(app: FastAPI) -> FakeStorage:
    app.state.storage = FakeStorage()
    return app.state.storage


async def sign_up(client: AsyncClient, email: str = "ada@example.com") -> None:
    response = await client.post(
        "/api/auth/signup", json={"email": email, "password": "a long password"}
    )
    assert response.status_code == 201


@pytest.fixture
async def signed_in(client: AsyncClient, storage: FakeStorage) -> AsyncClient:
    await sign_up(client)
    return client


@pytest.fixture
async def other(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        await sign_up(client, "bob@example.com")
        yield client


async def start(
    client: AsyncClient, name: str = "notes.txt", size: int = 5, type: str = "text/plain"
) -> Response:
    return await client.post("/api/files", json={"name": name, "size": size, "type": type})


async def rows(app: FastAPI) -> list[File]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(File).order_by(File.created_at)))


async def upload(
    app: FastAPI, client: AsyncClient, storage: FakeStorage, name: str = "notes.txt"
) -> str:
    started = (await start(client, name)).json()
    file_id = started["file"]["id"]
    [row] = [row for row in await rows(app) if str(row.id) == file_id]
    storage.objects[row.key] = Info(row.size, row.content_type)
    assert (await client.post(f"/api/files/{file_id}/finish")).status_code == 200
    return file_id


async def age(app: FastAPI, by: timedelta) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(File).values(created_at=func.now() - by))


async def test_routes_exist_only_with_a_storage_platform(client: AsyncClient) -> None:
    assert (await client.get("/api/config")).json()["files"] is True
    assert (await client.get("/api/files")).status_code == 401


async def test_without_a_storage_platform_there_are_no_file_routes(settings: Settings) -> None:
    settings.storage_provider = None
    async with AsyncClient(
        transport=ASGITransport(create_app(settings)), base_url="http://t"
    ) as off:
        assert (await off.get("/api/files")).status_code == 404
        assert (await off.get("/api/config")).json()["files"] is False


async def test_upload_finish_list_download_and_delete(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    started = await start(signed_in, "résumé <1>.html", 5, "Text/HTML")
    assert started.status_code == 201
    body = started.json()
    assert body["upload"]["headers"] == {"Content-Type": "text/html"}
    assert body["file"]["name"] == "résumé <1>.html"
    file_id = body["file"]["id"]
    # Not listed and not downloadable until it has arrived.
    assert (await signed_in.get("/api/files")).json()["files"] == []
    assert (await signed_in.get(f"/api/files/{file_id}/download")).status_code == 404

    [row] = await rows(app)
    assert row.key == f"files/{row.user_id}/{row.id}"
    storage.objects[row.key] = Info(5, "text/html")
    finished = await signed_in.post(f"/api/files/{file_id}/finish")
    assert finished.json() == body["file"]
    assert (await signed_in.post(f"/api/files/{file_id}/finish")).json() == body["file"]

    assert (await signed_in.get("/api/files")).json() == {
        "files": [body["file"]],
        "used_bytes": 5,
        "max_total_bytes": 25 * MB,
        "max_file_bytes": 10 * MB,
    }
    download = await signed_in.get(f"/api/files/{file_id}/download")
    assert download.json()["url"].startswith(f"https://storage.test/{row.key}?")

    assert (await signed_in.delete(f"/api/files/{file_id}")).status_code == 204
    assert storage.objects == {}
    assert (await signed_in.get("/api/files")).json()["files"] == []
    assert (await signed_in.get(f"/api/files/{file_id}/download")).status_code == 404
    assert (await signed_in.delete(f"/api/files/{file_id}")).status_code == 404


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("", "application/octet-stream"),
        ("image/svg+xml", "image/svg+xml"),
        ("text/plain; charset=utf-8", "application/octet-stream"),
        ("text/html\r\nx: y", "application/octet-stream"),
        ("tëxt/plain", "application/octet-stream"),
        ("a/" + "b" * 200, "application/octet-stream"),
    ],
)
async def test_only_a_plain_type_is_kept(signed_in: AsyncClient, given: str, kept: str) -> None:
    assert (await start(signed_in, type=given)).json()["file"]["type"] == kept


@pytest.mark.parametrize("name", ["", "   ", "a\x00b", "a\nb", "x" * 256])
async def test_a_bad_name_is_refused(signed_in: AsyncClient, name: str) -> None:
    assert (await start(signed_in, name)).status_code == 422


async def test_a_name_that_is_not_text_is_refused(signed_in: AsyncClient) -> None:
    response = await signed_in.post(
        "/api/files",
        content=b'{"name": "a\\ud800", "size": 1, "type": ""}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("size", [-1, 1.5])
async def test_a_bad_size_is_refused(signed_in: AsyncClient, size: float) -> None:
    response = await signed_in.post("/api/files", json={"name": "a", "size": size, "type": ""})
    assert response.status_code == 422


async def test_an_empty_file_is_a_file(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    assert (await start(signed_in, size=0)).status_code == 201


async def test_a_file_over_the_limit_is_refused(signed_in: AsyncClient) -> None:
    response = await start(signed_in, size=10 * MB + 1)
    assert response.status_code == 413
    assert response.json() == {"detail": "This file is too large. The limit is 10 MB."}


async def test_the_space_of_one_user_is_limited(signed_in: AsyncClient, other: AsyncClient) -> None:
    for _ in range(2):
        assert (await start(signed_in, size=10 * MB)).status_code == 201
    response = await start(signed_in, size=6 * MB)
    assert response.status_code == 409
    assert response.json() == {"detail": "Not enough space. Delete a file and try again."}
    assert (await start(other, size=10 * MB)).status_code == 201


async def test_the_number_of_files_is_limited(app: FastAPI, signed_in: AsyncClient) -> None:
    for _ in range(4):
        assert (await start(signed_in)).status_code == 201
    response = await start(signed_in)
    assert response.status_code == 409
    assert response.json() == {"detail": "You have 4 files, the most allowed. Delete one first."}


async def test_deleting_frees_space_but_not_at_once_for_a_flood(
    app: FastAPI, signed_in: AsyncClient
) -> None:
    """An upload address still works after its file is deleted, so new ones are counted too."""
    for _ in range(2):
        file_id = (await start(signed_in, size=10 * MB)).json()["file"]["id"]
        assert (await signed_in.delete(f"/api/files/{file_id}")).status_code == 204
    response = await start(signed_in, size=10 * MB)
    assert response.status_code == 429
    assert response.json() == {"detail": "You uploaded a lot just now. Try again in 10 minutes."}
    await age(app, timedelta(minutes=11))
    assert (await start(signed_in, size=10 * MB)).status_code == 201


async def test_finish_before_the_upload_arrived(signed_in: AsyncClient) -> None:
    file_id = (await start(signed_in)).json()["file"]["id"]
    response = await signed_in.post(f"/api/files/{file_id}/finish")
    assert response.status_code == 409
    assert response.json() == {"detail": "The upload did not arrive. Try again."}


@pytest.mark.parametrize("found", [Info(6, "text/plain"), Info(5, "text/html")])
@pytest.mark.parametrize("storage_fails", [False, True])
async def test_a_different_upload_is_removed(
    app: FastAPI,
    signed_in: AsyncClient,
    storage: FakeStorage,
    found: Info,
    storage_fails: bool,
) -> None:
    file_id = (await start(signed_in)).json()["file"]["id"]
    [row] = await rows(app)
    storage.objects[row.key] = found

    async def fail(key: str) -> None:
        raise PlatformError("Fake", 500)

    if storage_fails:
        storage.delete = fail
    response = await signed_in.post(f"/api/files/{file_id}/finish")
    assert response.status_code == 400
    assert response.json() == {"detail": "The upload is not the file you chose. It was removed."}
    [row] = await rows(app)
    assert row.state == "deleted"
    assert (row.key in storage.objects) is storage_fails
    assert (await signed_in.post(f"/api/files/{file_id}/finish")).status_code == 404


async def test_a_type_with_parameters_from_storage_still_matches(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    file_id = (await start(signed_in)).json()["file"]["id"]
    [row] = await rows(app)
    storage.objects[row.key] = Info(5, "Text/Plain; charset=utf-8")
    assert (await signed_in.post(f"/api/files/{file_id}/finish")).status_code == 200


async def test_another_users_file_does_not_exist(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage, other: AsyncClient
) -> None:
    file_id = await upload(app, signed_in, storage)
    for response in (
        await other.post(f"/api/files/{file_id}/finish"),
        await other.get(f"/api/files/{file_id}/download"),
        await other.delete(f"/api/files/{file_id}"),
        await signed_in.get(f"/api/files/{uuid4()}/download"),
    ):
        assert response.status_code == 404
        assert response.json() == {"detail": "That file does not exist."}
    assert (await other.get("/api/files")).json()["files"] == []
    assert storage.objects


async def test_delete_from_another_site_is_refused(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    file_id = await upload(app, signed_in, storage)
    response = await signed_in.delete(
        f"/api/files/{file_id}", headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403
    assert storage.objects


async def test_storage_trouble_is_one_plain_sentence(
    app: FastAPI,
    signed_in: AsyncClient,
    storage: FakeStorage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    file_id = await upload(app, signed_in, storage)
    storage.failing = True
    for response in (
        await start(signed_in),
        await signed_in.get(f"/api/files/{file_id}/download"),
    ):
        assert response.status_code == 502
        assert response.json() == {"detail": "Storage did not answer. Try again."}
    assert len(await rows(app)) == 1
    assert "platform=Fake status=500" in caplog.text
    # The file is gone for the user even while storage is down. The command removes it later.
    assert (await signed_in.delete(f"/api/files/{file_id}")).status_code == 204
    assert storage.objects


async def test_logs_hold_no_signed_address(
    app: FastAPI,
    signed_in: AsyncClient,
    storage: FakeStorage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    file_id = await upload(app, signed_in, storage)
    await signed_in.get(f"/api/files/{file_id}/download")
    assert "signature=secret" not in caplog.text


async def clean(app: FastAPI, storage: FakeStorage) -> int:
    return await files.clean(app.state.sessions, storage)


async def test_clean_removes_uploads_never_finished_after_a_day(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    kept = await upload(app, signed_in, storage)
    await start(signed_in)
    [_, pending] = await rows(app)
    storage.objects[pending.key] = Info(5, "text/plain")

    await age(app, timedelta(hours=23))
    assert await clean(app, storage) == 0
    assert len(await rows(app)) == 2 and len(storage.objects) == 2

    await age(app, timedelta(hours=25))
    assert await clean(app, storage) == 0
    assert [str(row.id) for row in await rows(app)] == [kept]
    assert pending.key not in storage.objects and len(storage.objects) == 1


async def test_clean_removes_what_was_deleted_and_forgets_it_after_a_day(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    file_id = await upload(app, signed_in, storage)
    [row] = await rows(app)
    await signed_in.delete(f"/api/files/{file_id}")
    # An upload address used again after the delete puts the object back.
    storage.objects[row.key] = Info(5, "text/plain")
    assert await clean(app, storage) == 0
    assert storage.objects == {}
    assert len(await rows(app)) == 1
    await age(app, timedelta(hours=25))
    assert await clean(app, storage) == 0
    assert await rows(app) == []


async def test_clean_removes_the_files_of_a_deleted_account(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    await upload(app, signed_in, storage)
    async with app.state.sessions.begin() as session:
        await session.execute(delete(User))
    [row] = await rows(app)
    assert row.user_id is None
    assert await clean(app, storage) == 0
    assert storage.objects == {}
    await age(app, timedelta(hours=25))
    assert await clean(app, storage) == 0
    assert await rows(app) == []


async def test_clean_keeps_what_storage_could_not_delete(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    file_id = await upload(app, signed_in, storage)
    await signed_in.delete(f"/api/files/{file_id}")
    await age(app, timedelta(hours=25))
    storage.failing = True
    assert await clean(app, storage) == 1
    assert len(await rows(app)) == 1


async def test_clean_skips_a_row_that_is_gone_meanwhile(
    app: FastAPI, signed_in: AsyncClient, storage: FakeStorage
) -> None:
    for name in ("a", "b"):
        await signed_in.delete(f"/api/files/{await upload(app, signed_in, storage, name)}")

    async def delete_both(key: str) -> None:
        async with app.state.sessions.begin() as session:
            await session.execute(delete(File).where(File.key != key))

    storage.delete = delete_both
    assert await clean(app, storage) == 0


@pytest.mark.parametrize(("failures", "status"), [(0, 0), (2, 1)])
async def test_the_command_cleans_with_the_configured_platform(
    failures: int,
    status: int,
    settings: Settings,
    tables: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_clean(sessions: object, storage: object) -> int:
        assert type(storage).__name__ == "S3"
        return failures

    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("STORAGE_PROVIDER", "rustfs")
    monkeypatch.setattr(files, "clean", fake_clean)
    assert await files.main() == status
    assert logging.getLogger("httpx").level == logging.WARNING


def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(coroutine: Coroutine[object, object, int]) -> int:
        coroutine.close()
        return 0

    monkeypatch.setattr(asyncio, "run", fake)
    with pytest.warns(RuntimeWarning), pytest.raises(SystemExit) as caught:
        runpy.run_module("app.files", run_name="__main__")
    assert caught.value.code == 0


async def test_the_command_needs_a_storage_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x@127.0.0.1/x")
    monkeypatch.delenv("STORAGE_PROVIDER", raising=False)
    with pytest.raises(SystemExit, match="Set STORAGE_PROVIDER"):
        await files.main()

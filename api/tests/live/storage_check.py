"""A check against a real storage server. It is not part of the normal test run.

    uv run pytest tests/live/storage_check.py

STORAGE_CHECK_PROVIDER names the platform (default rustfs; "s3" for Amazon S3). Its S3_* settings
come from the environment, and the key must be limited to a bucket kept for this check.
The bucket needs a CORS rule for WEB_ORIGIN, http://localhost:3000.
STORAGE_CHECK_RESTART is a command that restarts the server, such as
"docker restart ogstore-rustfs". Without it the restart step does not restart anything.
"""

import asyncio
import os
import shlex
from collections.abc import AsyncIterator
from datetime import timedelta
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, update

from app import files
from app.config import Settings
from app.models import File
from app.platforms import PlatformError, connect
from app.platforms.storage import Info, Storage

PROVIDER = os.environ.get("STORAGE_CHECK_PROVIDER", "rustfs")
RESTART = os.environ.get("STORAGE_CHECK_RESTART")
ORIGIN = "http://localhost:3000"
MB = 1024 * 1024
ODD = "my report +1 (final) ü 日本.txt"
LONG = timedelta(minutes=5)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.storage_provider = PROVIDER
    return settings


@pytest.fixture
async def http() -> AsyncIterator[AsyncClient]:
    """The browser: it talks to the storage itself."""
    async with AsyncClient(timeout=120) as client:
        yield client


@pytest.fixture
async def storage(http: AsyncClient) -> Storage:
    return connect("storage", PROVIDER, http, Storage)


@pytest.fixture
def prefix() -> str:
    return f"check/{uuid4()}/"


async def put(http: AsyncClient, url: str, headers: dict[str, str], body: bytes) -> int:
    return (await http.put(url, content=body, headers=headers)).status_code


@pytest.mark.parametrize("body", [b"", b"hello", os.urandom(60 * MB)], ids=["empty", "5B", "60MB"])
async def test_upload_read_list_download_delete(
    http: AsyncClient, storage: Storage, prefix: str, body: bytes
) -> None:
    key = prefix + ODD
    assert await storage.info(key) is None
    upload = await storage.upload_address(key, len(body), "text/plain", LONG)
    assert await put(http, upload.url, upload.headers, body) == 200
    assert await storage.info(key) == Info(len(body), "text/plain")
    assert await storage.keys(prefix) == [key]

    response = await http.get(await storage.download_address(key, ODD, LONG))
    assert response.status_code == 200
    assert response.content == body
    assert response.headers["content-type"] == "application/octet-stream"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert f"filename*=UTF-8''{quote(ODD, safe='')}" in disposition

    await storage.delete(key)
    await storage.delete(key)
    assert await storage.info(key) is None
    assert await storage.keys(prefix) == []


async def test_the_storage_holds_an_upload_to_its_size_and_type(
    http: AsyncClient, storage: Storage, prefix: str
) -> None:
    key = prefix + "a"
    upload = await storage.upload_address(key, 10, "text/plain", LONG)
    assert await put(http, upload.url, upload.headers, b"x" * 11) == 403
    assert await put(http, upload.url, upload.headers, b"x" * 9) == 403
    assert await put(http, upload.url, {"Content-Type": "text/html"}, b"x" * 10) == 403
    assert await storage.info(key) is None


async def test_a_changed_address_is_refused(
    http: AsyncClient, storage: Storage, prefix: str
) -> None:
    upload = await storage.upload_address(prefix + "a", 1, "text/plain", LONG)
    for changed in (
        upload.url.replace("/a?", "/b?"),
        upload.url.replace("X-Amz-Expires=300", "X-Amz-Expires=3000"),
    ):
        assert changed != upload.url
        assert await put(http, changed, upload.headers, b"x") == 403
    assert await storage.keys(prefix) == []
    assert await put(http, upload.url, upload.headers, b"x") == 200
    download = await storage.download_address(prefix + "a", "a", LONG)
    assert (await http.get(download.replace("attachment", "inline"))).status_code == 403
    assert (await http.get(download.partition("?")[0])).status_code == 403
    assert (await http.delete(download)).status_code == 403
    await storage.delete(prefix + "a")


async def test_an_expired_address_is_refused(
    http: AsyncClient, storage: Storage, prefix: str
) -> None:
    short = timedelta(seconds=1)
    upload = await storage.upload_address(prefix + "a", 1, "text/plain", short)
    download = await storage.download_address(prefix + "a", "a", short)
    await asyncio.sleep(2.5)
    assert await put(http, upload.url, upload.headers, b"x") == 403
    assert (await http.get(download)).status_code == 403


async def test_a_wrong_key_is_refused(
    http: AsyncClient, prefix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "not-the-key-of-this-bucket")
    wrong = connect("storage", PROVIDER, http, Storage)
    upload = await wrong.upload_address(prefix + "a", 1, "text/plain", LONG)
    assert await put(http, upload.url, upload.headers, b"x") == 403
    with pytest.raises(PlatformError) as caught:
        await wrong.keys(prefix)
    assert caught.value.http_status == 403


async def restart(storage: Storage) -> None:
    if not RESTART:
        return
    process = await asyncio.create_subprocess_exec(*shlex.split(RESTART))
    assert await process.wait() == 0
    for _ in range(60):
        try:
            await storage.info("check/ready")
            return
        except PlatformError:
            await asyncio.sleep(0.5)
    pytest.fail("The storage did not come back.")


async def browser_upload(
    client: AsyncClient, http: AsyncClient, name: str, body: bytes, type: str
) -> str:
    started = await client.post("/api/files", json={"name": name, "size": len(body), "type": type})
    assert started.status_code == 201, started.text
    upload = started.json()["upload"]
    assert await put(http, upload["url"], upload["headers"] | {"Origin": ORIGIN}, body) == 200
    return started.json()["file"]["id"]


async def test_the_whole_browser_flow(
    app: FastAPI, client: AsyncClient, http: AsyncClient, storage: Storage
) -> None:
    signup = await client.post(
        "/api/auth/signup", json={"email": "ada@example.com", "password": "a long password"}
    )
    assert signup.status_code == 201
    large = os.urandom(60 * MB)
    chosen = [
        (ODD, b"hello", "text/plain"),
        ("empty", b"", ""),
        ("large.bin", large, "application/octet-stream"),
        ("page.html", b"<script>alert(1)</script>", "text/html"),
        ("picture.svg", b"<svg onload='alert(1)'/>", "image/svg+xml"),
    ]
    too_large = {"name": "x", "size": 101 * MB, "type": ""}
    assert (await client.post("/api/files", json=too_large)).status_code == 413

    started = await client.post("/api/files", json={"name": "a", "size": 1, "type": "text/plain"})
    address = started.json()["upload"]["url"]

    async def preflight(origin: str) -> httpx.Response:
        return await http.options(
            address,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert (await preflight(ORIGIN)).headers["access-control-allow-origin"] == ORIGIN
    refused = await preflight("http://evil.example")
    assert "access-control-allow-origin" not in refused.headers
    assert (await client.delete(f"/api/files/{started.json()['file']['id']}")).status_code == 204

    ids = [await browser_upload(client, http, *item) for item in chosen]
    await restart(storage)
    for file_id in ids:
        assert (await client.post(f"/api/files/{file_id}/finish")).status_code == 200
    await restart(storage)

    listed = (await client.get("/api/files")).json()
    assert [file["name"] for file in listed["files"]] == [name for name, _, _ in chosen][::-1]
    assert listed["used_bytes"] == sum(len(body) for _, body, _ in chosen)
    for file_id, (_, body, _) in zip(ids, chosen, strict=True):
        url = (await client.get(f"/api/files/{file_id}/download")).json()["url"]
        response = await http.get(url, headers={"Origin": ORIGIN})
        assert response.content == body
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.headers["content-type"] == "application/octet-stream"
        assert (await client.delete(f"/api/files/{file_id}")).status_code == 204
        assert (await http.get(url)).status_code == 404

    # An upload that arrives and is never finished goes with the command, a day later.
    await browser_upload(client, http, "left", b"left behind", "text/plain")
    async with app.state.sessions.begin() as session:
        await session.execute(update(File).values(created_at=func.now() - timedelta(days=2)))
    assert await files.clean(app.state.sessions, storage) == 0
    user = (await client.get("/api/auth/me")).json()["id"]
    assert await storage.keys(f"files/{user}/") == []

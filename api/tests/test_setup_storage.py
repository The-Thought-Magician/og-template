import asyncio
import base64
import hashlib
import json
import runpy
from collections.abc import Coroutine
from xml.etree import ElementTree

import httpx
import pytest

from app.platforms import PlatformError
from scripts import setup_storage

VALUES = {
    "RUSTFS_ACCESS_KEY": "test-root",
    "RUSTFS_SECRET_KEY": "test-root-secret",
    "S3_ENDPOINT": "http://127.0.0.1:9000/",
    "S3_BUCKET": "test-bucket",
    "S3_ACCESS_KEY_ID": "test-app",
    "S3_SECRET_ACCESS_KEY": "test-app-secret",
}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: str) -> setup_storage.Settings:
    monkeypatch.chdir(tmp_path)
    for name, value in VALUES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("WEB_ORIGIN", "https://app.example.com")
    return setup_storage.Settings.read()


class Server:
    def __init__(self, bucket_status: int = 200) -> None:
        self.bucket_status = bucket_status
        self.requests: list[httpx.Request] = []

    async def run(self, settings: setup_storage.Settings) -> None:
        def answer(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            first = len(self.requests) == 1
            return httpx.Response(self.bucket_status if first else 200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            await setup_storage.set_up(http, settings)


@pytest.mark.parametrize("bucket_status", [200, 409])
async def test_makes_a_bucket_a_cors_rule_and_a_key_for_that_bucket_only(
    settings: setup_storage.Settings, bucket_status: int
) -> None:
    server = Server(bucket_status)
    await server.run(settings)
    assert [(r.method, str(r.url)) for r in server.requests] == [
        ("PUT", "http://127.0.0.1:9000/test-bucket"),
        ("PUT", "http://127.0.0.1:9000/test-bucket?cors="),
        ("PUT", "http://127.0.0.1:9000/rustfs/admin/v3/add-canned-policy?name=app-test-bucket"),
        ("PUT", "http://127.0.0.1:9000/rustfs/admin/v3/add-user?accessKey=test-app"),
        (
            "PUT",
            "http://127.0.0.1:9000/rustfs/admin/v3/set-user-or-group-policy"
            "?policyName=app-test-bucket&userOrGroup=test-app&isGroup=false",
        ),
    ]
    for request in server.requests:
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=test-root/")
    cors = server.requests[1]
    assert base64.b64decode(cors.headers["content-md5"]) == hashlib.md5(cors.content).digest()
    rule = ElementTree.fromstring(cors.content).find("CORSRule")
    assert rule is not None
    assert [(item.tag, item.text) for item in rule] == [
        ("AllowedOrigin", "https://app.example.com"),
        ("AllowedMethod", "PUT"),
        ("AllowedMethod", "GET"),
        ("AllowedHeader", "content-type"),
    ]
    policy = json.loads(server.requests[2].content)
    assert [(s["Action"], s["Resource"]) for s in policy["Statement"]] == [
        (["s3:ListBucket"], ["arn:aws:s3:::test-bucket"]),
        (
            ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
            ["arn:aws:s3:::test-bucket/*"],
        ),
    ]
    assert json.loads(server.requests[3].content) == {
        "secretKey": "test-app-secret",
        "status": "enabled",
    }


async def test_another_refusal_stops(settings: setup_storage.Settings) -> None:
    server = Server(403)
    with pytest.raises(PlatformError) as caught:
        await server.run(settings)
    assert caught.value.http_status == 403
    assert len(server.requests) == 1


def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []

    def fake(coroutine: Coroutine[object, object, None]) -> None:
        ran.append(coroutine.__qualname__)
        coroutine.close()

    monkeypatch.setattr(asyncio, "run", fake)
    with pytest.warns(RuntimeWarning):
        runpy.run_module("scripts.setup_storage", run_name="__main__")
    assert ran == ["main"]


async def test_the_command_runs_with_the_settings(
    settings: setup_storage.Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[str] = []

    async def fake(http: httpx.AsyncClient, given: setup_storage.Settings) -> None:
        seen.append(given.s3_bucket)

    monkeypatch.setattr(setup_storage, "set_up", fake)
    await setup_storage.main()
    assert seen == ["test-bucket"]
    assert capsys.readouterr().out == "The bucket test-bucket and its key are ready.\n"

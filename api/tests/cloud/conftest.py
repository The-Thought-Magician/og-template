"""The cloud server in process, and a client that signs like an AWS SDK."""

import json
import os
import secrets
import socket
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.cloud import server
from app.cloud.auth import add_key
from app.cloud.server import create_app
from app.config import Settings
from app.platforms.aws import sign
from tests.reset import empty_tables

SECRET = "test-secret"


def free_port() -> int:
    """A port that nothing uses, for both TCP and UDP. It is below the range the system hands out
    by itself, so another test's connection does not take it before it is used."""
    while True:
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            port = secrets.choice(range(20_000, 32_000))
            try:
                tcp.bind(("127.0.0.1", port))
                udp.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port


# The proxy and the DNS server listen on fixed ports by default. Test runs side by side, as in CI,
# would take them from each other, so each run has its own.
for _name in ("NETWORK_PROXY_PORT", "NETWORK_DNS_PORT"):
    os.environ[_name] = str(free_port())


class Refused(Exception):
    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(code, status, message)
        self.code = code
        self.status = status
        self.message = message


@dataclass
class Aws:
    http: httpx.AsyncClient
    key: str = "test-key"
    secret: str = "test-key-secret"

    async def send(
        self,
        method: str,
        path: str,
        body: bytes,
        headers: dict[str, str],
        service: str,
        *,
        when: datetime | None = None,
        region: str = "us-east-1",
    ) -> httpx.Response:
        headers = {"host": "test"} | headers
        headers |= sign(
            method,
            httpx.URL(f"http://test{path}"),
            headers,
            body,
            access_key=self.key,
            secret_key=self.secret,
            region=region,
            service=service,
            when=when or datetime.now(UTC),
        )
        return await self.http.request(method, path, content=body, headers=headers)

    async def sqs(self, action: str, **params: object) -> dict[str, Any]:
        headers = {
            "content-type": "application/x-amz-json-1.0",
            "x-amz-target": f"AmazonSQS.{action}",
        }
        response = await self.send("POST", "/", json.dumps(params).encode(), headers, "sqs")
        if response.status_code != 200:
            body = response.json()
            code = body["__type"].rpartition("#")[2]
            raise Refused(code, response.status_code, body["message"])
        return response.json()

    async def query(
        self, form: dict[str, str], path: str = "/", method: str = "POST"
    ) -> tuple[int, ElementTree.Element]:
        encoded = urlencode(form)
        headers = {"content-type": "application/x-www-form-urlencoded"}
        if method == "GET":
            response = await self.send("GET", f"{path}?{encoded}", b"", {}, "sqs")
        else:
            response = await self.send("POST", path, encoded.encode(), headers, "sqs")
        root = ElementTree.fromstring(response.content)
        for node in root.iter():
            node.tag = node.tag.split("}")[-1]
        return response.status_code, root

    async def scheduler(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        content = b"" if body is None else json.dumps(body).encode()
        headers = {} if body is None else {"content-type": "application/json"}
        response = await self.send(method, path, content, headers, "scheduler")
        if response.status_code != 200:
            code = response.headers["x-amzn-errortype"]
            raise Refused(code, response.status_code, response.json()["Message"])
        return response.json()

    async def queue(self, name: str, **attributes: str) -> str:
        if name.endswith(".fifo"):
            attributes["FifoQueue"] = "true"
        made = await self.sqs("CreateQueue", QueueName=name, Attributes=attributes)
        return made["QueueUrl"]

    async def receive(self, url: str, **params: object) -> list[dict[str, Any]]:
        params = {"MaxNumberOfMessages": 10} | params
        return (await self.sqs("ReceiveMessage", QueueUrl=url, **params)).get("Messages", [])

    async def bodies(self, url: str, **params: object) -> list[str]:
        return [message["Body"] for message in await self.receive(url, **params)]


def arn(name: str) -> str:
    return f"arn:aws:sqs:us-east-1:000000000000:{name}"


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    # The identity calls are off by default; the tests of the cloud turn them on here.
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET), "identity_enabled": True})


@pytest.fixture(autouse=True)
def no_purge_by_itself(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The secrets tests read a secret past its time before the background loop removes it. On a
    slow machine the loop's first round could come in between, so there it removes none."""
    if not request.node.path.name.startswith("test_secrets_"):
        return

    async def nothing(*_: object) -> None:
        pass

    monkeypatch.setattr(server, "secret_store", SimpleNamespace(purge=nothing))
    monkeypatch.setattr(server, "purge_secret_versions", nothing)


@pytest.fixture(autouse=True)
async def closed_engines(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Closes the database pool of every cloud app a test makes. Only an app that is started closes
    its own, and the pools of the others would use up the server's connections."""
    made: list[AsyncEngine] = []

    def make(*args: Any, **options: Any) -> AsyncEngine:
        made.append(create_async_engine(*args, **options))
        return made[-1]

    monkeypatch.setattr(server, "create_async_engine", make)
    yield
    for engine in made:
        await engine.dispose()


@pytest.fixture
async def cloud(tables: None, cloud_settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        await add_key(session, SECRET, "", "", "test-key", "test-key-secret")
        await add_key(session, SECRET, "app-", "app-", "test-limited", "test-limited-secret")
        await add_key(session, SECRET, None, None, "test-none", "test-none-secret")
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http)


@pytest.fixture
def limited(aws: Aws) -> Aws:
    return Aws(aws.http, "test-limited", "test-limited-secret")


@pytest.fixture
def nothing(aws: Aws) -> Aws:
    return Aws(aws.http, "test-none", "test-none-secret")


async def refusal(work: Awaitable[object]) -> str:
    """The error code a request is refused with."""
    with pytest.raises(Refused) as caught:
        await work
    return caught.value.code

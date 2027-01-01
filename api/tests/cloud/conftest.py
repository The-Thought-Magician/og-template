"""The cloud server in process, and a client that signs like an AWS SDK."""

import json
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
from sqlalchemy import text

from app.cloud import server
from app.cloud.auth import add_key
from app.cloud.server import create_app
from app.config import Settings
from app.models import Base
from app.platforms.aws import sign

SECRET = "test-secret"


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
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET)})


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


@pytest.fixture
async def cloud(tables: None, cloud_settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        names = ", ".join(table.name for table in Base.metadata.sorted_tables)
        await session.execute(text(f"TRUNCATE {names} CASCADE"))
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

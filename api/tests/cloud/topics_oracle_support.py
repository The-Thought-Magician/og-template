"""Helpers for the Oracle Queue and Notifications tests: keys made in the test, calls signed the way
the official client signs them, and a fake sender for pushes. No cloud is called, and no key here
is a real one."""

import json
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import text

from app import config
from app.cloud.server import create_app
from app.cloud.topics import push
from app.models import Base

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key

TENANCY = "ocid1.tenancy.oc1..aaa"
KEY = f"{TENANCY}/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
LIMITED = f"{TENANCY}/ocid1.user.oc1..ccc/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
COMPARTMENT = "ocid1.compartment.oc1..comp"


@dataclass
class Api:
    http: httpx.AsyncClient
    private: rsa.RSAPrivateKey
    key: str

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        query: str = "",
        headers: dict[str, str] | None = None,
        raw: bytes | None = None,
        key: str | None = None,
        sign: bool = True,
    ) -> httpx.Response:
        content = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        target = path + (f"?{query}" if query else "")
        sent = dict(headers or {})
        if sign:
            sent |= signed(self.private, key or self.key, method, target, content)
        return await self.http.request(method, target, content=content, headers=sent)


def signed(
    private: rsa.RSAPrivateKey, key: str, method: str, target: str, body: bytes
) -> dict[str, str]:
    """The Signature header, with the names the official client signs (date, host, and for a body
    the length, type and digest)."""
    values = {"date": http_date(datetime.now(UTC)), "host": "test"}
    names = ["(request-target)", "date", "host"]
    if method in ("POST", "PUT", "PATCH"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
        names += ["content-length", "content-type", "x-content-sha256"]
    lines = [("(request-target)", f"{method.lower()} {target}")]
    lines += [(name, values[name]) for name in names[1:]]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(private, lines)}"'
    )
    return values | {"authorization": f"Signature {params}"}


@pytest.fixture
async def oracle_app(tables: None, cloud_settings: config.Settings) -> AsyncIterator[FastAPI]:
    """A server that is not started: its background loop does not run, so a test calls the
    delivery step itself."""
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        names = ", ".join(table.name for table in Base.metadata.sorted_tables)
        await session.execute(text(f"TRUNCATE {names} CASCADE"))
    yield app


@pytest.fixture
async def api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key that may use every name, and the client that signs with it."""
    private, public = rsa_pair()
    await store_key(
        oracle_app, id=KEY, cloud="oracle", public_key=public, queue_prefix="", group_prefix=""
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, KEY)


@pytest.fixture
async def limited_api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key that may use only the names that start with `app-`."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=LIMITED,
        cloud="oracle",
        public_key=public,
        queue_prefix="app-",
        group_prefix="app-",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, LIMITED)


@pytest.fixture
def fake_sender(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Answers every push with `holder["handler"](request)`, and records the requests it saw. No
    network call is made."""
    holder: dict[str, Any] = {"handler": lambda request: httpx.Response(200), "seen": []}
    real = httpx.AsyncClient

    def record(request: httpx.Request) -> httpx.Response:
        holder["seen"].append(request)
        return holder["handler"](request)

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(record), **kwargs)

    monkeypatch.setattr(push.httpx, "AsyncClient", factory)
    yield holder


def fail_with(status: int) -> Callable[[httpx.Request], httpx.Response]:
    """A handler for the fake sender that answers with one status."""
    return lambda request: httpx.Response(status)

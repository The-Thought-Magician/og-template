"""Helpers of the Google data tests: a token of a test key, REST calls through the cloud app, and
the scope of a key. The tests that use them run against Postgres, in the `cloud` fixture."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import auth, keys, tokens
from app.config import Settings

DB = "projects/p/databases/(default)"
DOCS = f"{DB}/documents"


def token(settings: Settings, key_id: str) -> str:
    """A token the token address would give a key; the server checks it and its key."""
    return tokens.issue(auth.server_secret(settings), "google", {"key": key_id}, datetime.now(UTC))


async def make_key(
    cloud: FastAPI,
    settings: Settings,
    firestore: str | None = None,
    bigtable: str | None = None,
) -> str:
    """Makes a Google key of the app, with these name prefixes ("" means every name), and returns
    its id. A key made without a prefix for a service may use none of that service's names."""
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(
            session, settings, None, firestore=firestore, bigtable=bigtable
        )
    return str(json.loads(text)["private_key_id"])


class Google:
    """REST calls to the cloud app, signed with one key's token."""

    def __init__(self, http: httpx.AsyncClient, bearer: str) -> None:
        self.http = http
        self.bearer = bearer

    async def send(
        self, method: str, path: str, body: Any = None, query: str = ""
    ) -> httpx.Response:
        headers = {"authorization": f"Bearer {self.bearer}"}
        content = b""
        if body is not None:
            content = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        url = f"{path}?{query}" if query else path
        return await self.http.request(method, url, content=content, headers=headers)

    async def ok(self, method: str, path: str, body: Any = None, query: str = "") -> Any:
        response = await self.send(method, path, body, query)
        assert response.status_code == 200, response.text
        return response.json()

    async def refused(self, method: str, path: str, body: Any = None, query: str = "") -> str:
        """The Google error name a call is refused with; the status must be an error."""
        response = await self.send(method, path, body, query)
        assert response.status_code >= 400, response.text
        return response.json()["error"]["status"]


@pytest.fixture(autouse=True)
def google_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The data calls are off by default; these tests turn them on."""
    monkeypatch.setenv("GOOGLE_DATA_ENABLED", "true")


@pytest.fixture
async def google(cloud: FastAPI, cloud_settings: Settings) -> AsyncIterator[Google]:
    """A key that may use every Firestore database and Bigtable name."""
    key = await make_key(cloud, cloud_settings, firestore="", bigtable="")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Google(http, token(cloud_settings, key))


@pytest.fixture
async def limited_google(cloud: FastAPI, cloud_settings: Settings) -> AsyncIterator[Google]:
    """A key with the name prefix "app-" for Firestore databases and Bigtable names."""
    key = await make_key(cloud, cloud_settings, firestore="app-", bigtable="app-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Google(http, token(cloud_settings, key))

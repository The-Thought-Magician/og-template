"""Shared set-up of the Amazon network tests: a signing key whose network prefix is empty, so it
may use every name, and the client that signs with it. The key is made in the test; no cloud is
called."""

from collections.abc import AsyncIterator

import httpx
from fastapi import FastAPI

from app.cloud.auth import add_key

from .conftest import SECRET, Aws

NET_KEY = ("net-key", "net-key-secret")


async def open_aws(app: FastAPI) -> AsyncIterator[Aws]:
    async with app.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, *NET_KEY, network_prefix="")
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, *NET_KEY)

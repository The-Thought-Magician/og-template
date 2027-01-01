"""The owner's list of sites for the browser, and whether the browser is on and running."""

import asyncio
import socket
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from world import OWNER, sign_in

BASE = "/api/assistant/browser"


@pytest.fixture
def signed(client: AsyncClient, owner: UUID) -> AsyncClient:
    sign_in(client, OWNER)
    return client


@pytest.fixture
async def answering() -> AsyncIterator[str]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


def set_browser(app: FastAPI, url: str) -> None:
    app.state.settings = app.state.settings.model_copy(update={"assistant_browser_url": url})


async def overview(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(BASE)
    assert response.status_code == 200
    return response.json()


async def test_with_no_browser_set_up_the_page_says_off(signed: AsyncClient) -> None:
    assert await overview(signed) == {"on": False, "running": False, "sites": []}


async def test_a_browser_with_nothing_at_its_address_is_on_but_not_running(
    app: FastAPI, signed: AsyncClient
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    set_browser(app, f"http://127.0.0.1:{port}")
    assert await overview(signed) == {"on": True, "running": False, "sites": []}


async def test_a_running_browser_is_reported(
    app: FastAPI, signed: AsyncClient, answering: str
) -> None:
    set_browser(app, answering)
    assert (await overview(signed))["running"] is True


async def test_a_site_is_kept_as_a_lower_case_host_without_www(signed: AsyncClient) -> None:
    response = await signed.post(f"{BASE}/sites", json={"address": "https://WWW.Example.com/p"})
    assert response.status_code == 201
    assert response.json()["host"] == "example.com"
    sites = (await overview(signed))["sites"]
    assert [site["host"] for site in sites] == ["example.com"]


@pytest.mark.parametrize("address", ["localhost", "192.168.0.1", ""])
async def test_a_name_that_is_not_public_is_refused(signed: AsyncClient, address: str) -> None:
    response = await signed.post(f"{BASE}/sites", json={"address": address})
    assert response.status_code == 422
    assert "public site name" in response.json()["detail"]


async def test_a_site_already_on_the_list_is_refused(signed: AsyncClient) -> None:
    await signed.post(f"{BASE}/sites", json={"address": "example.com"})
    again = await signed.post(f"{BASE}/sites", json={"address": "WWW.example.com"})
    assert again.status_code == 409


async def test_there_are_at_most_fifty_sites(signed: AsyncClient) -> None:
    for number in range(50):
        added = await signed.post(f"{BASE}/sites", json={"address": f"site{number}.example"})
        assert added.status_code == 201
    full = await signed.post(f"{BASE}/sites", json={"address": "last.example"})
    assert full.status_code == 409
    assert "50 sites" in full.json()["detail"]


async def test_a_site_is_removed_and_a_missing_one_is_not_found(signed: AsyncClient) -> None:
    await signed.post(f"{BASE}/sites", json={"address": "example.com"})
    removed = await signed.delete(f"{BASE}/sites/EXAMPLE.com")
    assert removed.status_code == 204
    assert (await overview(signed))["sites"] == []
    assert (await signed.delete(f"{BASE}/sites/example.com")).status_code == 404

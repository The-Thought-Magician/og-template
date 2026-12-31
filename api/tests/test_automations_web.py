"""Web address steps: the checks of an address, the DNS answers that are refused, the signed
post to the checked address with no redirect, and the size limits. No network is used: the name
lookup and the HTTP transport are replaced."""

import asyncio
import hashlib
import hmac
import socket
from collections.abc import Callable

import httpx
import pytest

from app.automations import web


def answers(*addresses: str) -> Callable[..., object]:
    """A stand-in for the name lookup, which gives each address as the system would."""

    async def lookup(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, 443),
            )
            for address in addresses
        ]

    return lookup


def lookups(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", answers(*addresses))


def transport(
    monkeypatch: pytest.MonkeyPatch,
    reply: Callable[[httpx.Request], httpx.Response],
    seen: list[httpx.Request],
) -> None:
    """Every request the web step makes is answered by `reply`, and none leaves the test."""
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(request)

    def client(*, timeout: float, follow_redirects: bool) -> httpx.AsyncClient:
        return real(
            transport=httpx.MockTransport(handler),
            timeout=timeout,
            follow_redirects=follow_redirects,
        )

    monkeypatch.setattr(web.httpx, "AsyncClient", client)


async def test_a_name_with_only_public_addresses_resolves_to_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups(monkeypatch, "8.8.8.8", "8.8.4.4")
    assert await web.resolve("example.com") == "8.8.8.8"


async def test_a_name_with_one_private_address_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "8.8.8.8", "10.0.0.5")
    with pytest.raises(ValueError, match="not a public one"):
        await web.resolve("example.com")


async def test_a_name_that_does_not_resolve_is_refused_with_a_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", broken)
    with pytest.raises(ValueError, match="could not be found"):
        await web.resolve("nowhere.example")


async def test_the_data_goes_to_the_checked_address_with_the_name_and_a_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups(monkeypatch, "8.8.8.8")
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(204, content=b"ok"), seen)
    status = await web.send("https://example.com/hook?x=1", "the secret", b'{"a": 1}')
    assert status == 204
    [request] = seen
    assert str(request.url) == "https://8.8.8.8:443/hook?x=1"
    assert request.headers["host"] == "example.com"
    stamp = request.headers["x-timestamp"]
    expected = hmac.new(b"the secret", stamp.encode() + b'.{"a": 1}', hashlib.sha256).hexdigest()
    assert request.headers["x-signature"] == expected


async def test_an_ipv6_address_is_written_in_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "2606:4700::1111")
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(200), seen)
    assert await web.send("https://example.com/", "s", b"{}") == 200
    assert str(seen[0].url) == "https://[2606:4700::1111]:443/"


async def test_an_answer_is_read_only_up_to_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "8.8.8.8")
    big = b"x" * (web.MAX_BYTES * 2)
    transport(monkeypatch, lambda request: httpx.Response(200, content=big), [])
    assert await web.send("https://example.com/", "s", b"{}") == 200


async def test_data_over_the_limit_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(200), seen)
    with pytest.raises(ValueError, match="larger than 64 KB"):
        await web.send("https://example.com/", "s", b"x" * (web.MAX_BYTES + 1))
    assert seen == []


async def test_a_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "8.8.8.8")
    seen: list[httpx.Request] = []
    moved = httpx.Response(302, headers={"location": "https://evil.example/"})
    transport(monkeypatch, lambda request: moved, seen)
    assert await web.send("https://example.com/", "s", b"{}") == 302
    assert len(seen) == 1

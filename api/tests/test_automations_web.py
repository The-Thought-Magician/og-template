"""Web address steps: the checks of an address, the DNS answers that are refused, the signed
post to the checked address with no redirect, and the size limits. No network is used: the name
lookup and the HTTP transport are replaced."""

import asyncio
import hashlib
import hmac
import ipaddress
import socket
from collections.abc import AsyncIterator, Callable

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

    def client(*, timeout: float, follow_redirects: bool, trust_env: bool) -> httpx.AsyncClient:
        return real(
            transport=httpx.MockTransport(handler),
            timeout=timeout,
            follow_redirects=follow_redirects,
            trust_env=trust_env,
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
    assert str(request.url) == "https://8.8.8.8/hook?x=1"
    assert request.headers["host"] == "example.com"
    stamp = request.headers["x-timestamp"]
    expected = hmac.new(b"the secret", stamp.encode() + b'.{"a": 1}', hashlib.sha256).hexdigest()
    assert request.headers["x-signature"] == expected


async def test_an_ipv6_address_is_written_in_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "2606:4700::1111")
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(200), seen)
    assert await web.send("https://example.com/", "s", b"{}") == 200
    assert str(seen[0].url) == "https://[2606:4700::1111]/"


class Body(httpx.AsyncByteStream):
    """An answer body that records whether anyone read it."""

    def __init__(self) -> None:
        self.read = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read = True
        yield b"x" * 10


async def test_the_body_of_an_answer_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "8.8.8.8")
    body = Body()
    transport(monkeypatch, lambda request: httpx.Response(200, stream=body), [])
    assert await web.send("https://example.com/", "s", b"{}") == 200
    assert body.read is False


async def test_the_client_takes_no_proxy_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups(monkeypatch, "8.8.8.8")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    real = httpx.AsyncClient
    trusted: list[bool] = []

    def client(*, timeout: float, follow_redirects: bool, trust_env: bool) -> httpx.AsyncClient:
        trusted.append(trust_env)
        ok = httpx.MockTransport(lambda request: httpx.Response(200))
        return real(transport=ok, timeout=timeout, follow_redirects=follow_redirects)

    monkeypatch.setattr(web.httpx, "AsyncClient", client)
    assert await web.send("https://example.com/", "s", b"{}") == 200
    assert trusted == [False]


async def test_a_call_that_takes_longer_than_ten_seconds_is_ended_with_a_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*args: object, **kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(web, "TIMEOUT", 0.01)
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", never)
    with pytest.raises(ValueError, match="did not answer within 10 seconds"):
        await web.send("https://example.com/", "s", b"{}")


async def test_a_refused_address_makes_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "10.0.0.5")
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(200), seen)
    with pytest.raises(ValueError, match="not a public one"):
        await web.send("https://example.com/", "s", b"{}")
    assert seen == []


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


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("::ffff:10.0.0.1", False),
        ("::ffff:8.8.8.8", True),
        ("2002:0a00:0001::", False),
        ("2002:0808:0808::", True),
        ("64:ff9b::a00:1", False),
        ("64:ff9b::808:808", True),
        ("64:ff9b:1:a00:0:100::", False),
        ("64:ff9b:1:808:8:800::", True),
        ("::10.0.0.1", False),
        ("::8.8.8.8", True),
        ("fd00::1", False),
        ("2606:4700::1111", True),
    ],
)
def test_an_ipv4_address_inside_an_ipv6_one_is_judged_as_that_address(
    address: str, public: bool
) -> None:
    assert web.public(address) is public


@pytest.mark.parametrize(
    ("octets", "public"),
    [((10, 0, 0, 1), False), ((8, 8, 8, 8), True)],
)
def test_the_ipv4_part_of_the_local_nat64_prefix_is_judged(
    octets: tuple[int, int, int, int], public: bool
) -> None:
    # RFC 6052: the octets sit at bytes 6, 7, 9 and 10; byte 8 is always zero.
    a, b, c, d = octets
    raw = bytes.fromhex("0064ff9b0001") + bytes([a, b, 0, c, d]) + bytes(5)
    assert web.public(str(ipaddress.IPv6Address(raw))) is public


@pytest.mark.parametrize(
    ("server", "client", "public"),
    [("8.8.8.8", "8.8.4.4", True), ("8.8.8.8", "10.0.0.1", False), ("10.0.0.1", "8.8.8.8", False)],
)
def test_a_teredo_address_is_judged_by_its_server_and_its_client(
    server: str, client: str, public: bool
) -> None:
    # The client's address is stored inverted, bit by bit.
    inverted = bytes(octet ^ 0xFF for octet in ipaddress.IPv4Address(client).packed)
    raw = bytes.fromhex("20010000") + ipaddress.IPv4Address(server).packed + bytes(4) + inverted
    assert web.public(str(ipaddress.IPv6Address(raw))) is public


async def test_a_refused_ipv6_address_makes_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups(monkeypatch, "64:ff9b::a00:1")
    seen: list[httpx.Request] = []
    transport(monkeypatch, lambda request: httpx.Response(200), seen)
    with pytest.raises(ValueError, match="not a public one"):
        await web.send("https://example.com/", "s", b"{}")
    assert seen == []

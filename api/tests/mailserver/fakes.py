"""A DNS stand-in for the mail checks. Names that are not listed have no records."""

import ipaddress
from asyncio import StreamWriter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ssl import PROTOCOL_TLS_SERVER, SSLContext
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class FakeLookup:
    def __init__(
        self,
        txt: dict[str, list[str]] | None = None,
        mx: dict[str, list[tuple[int, str]]] | None = None,
        addresses: dict[str, list[str]] | None = None,
        ptr: dict[str, list[str]] | None = None,
    ) -> None:
        self.texts = txt or {}
        self.exchanges = mx or {}
        self.addrs = addresses or {}
        self.names = ptr or {}

    async def txt(self, name: str) -> list[str]:
        return list(self.texts.get(name, []))

    async def mx(self, name: str) -> list[tuple[int, str]]:
        return list(self.exchanges.get(name, []))

    async def addresses(self, name: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
        return [ipaddress.ip_address(a) for a in self.addrs.get(name, [])]

    async def ptr(self, ip: str) -> list[str]:
        return list(self.names.get(ip, []))


class FakeWriter:
    """Collects what a listener writes. `start_tls` records the call, so a test can see whether it
    ran."""

    def __init__(self, peer: str = "192.0.2.1", allow_tls: bool = True) -> None:
        self.out = b""
        self.peer = peer
        self.allow_tls = allow_tls
        self.tls_started = False

    def write(self, data: bytes) -> None:
        self.out += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None

    def get_extra_info(self, name: str) -> tuple[str, int] | None:
        return (self.peer, 25) if name == "peername" else None

    async def start_tls(self, context: SSLContext) -> None:
        assert self.allow_tls, "TLS must not start in this test"
        self.tls_started = True


def make_tls_context() -> SSLContext:
    """A server-side TLS context with no certificate. FakeWriter only records the handshake."""
    return SSLContext(PROTOCOL_TLS_SERVER)


def as_writer(fake: FakeWriter) -> StreamWriter:
    """The listeners use only the methods FakeWriter has, so it stands in for a StreamWriter.
    The cast is the one place where a fake takes a real writer's type."""
    return cast(StreamWriter, fake)


class RefusingSession:
    """Stands in for a session in a test that must fail before any query runs. Any use fails."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the database must not be used, but {name} was asked for")


def refusing_session() -> AsyncSession:
    return cast(AsyncSession, RefusingSession())


def refusing_sessions() -> async_sessionmaker[AsyncSession]:
    """A session maker for a test that must not open a session: opening one fails the test."""

    def open_session() -> AsyncSession:
        raise AssertionError("this test must not open a database session")

    return cast(async_sessionmaker[AsyncSession], open_session)


class FakeSession:
    """A session that only counts commits. A test that needs a query replaces the function that
    runs it."""

    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


def fake_session() -> AsyncSession:
    """A FakeSession typed as the session the code takes. The code under test never reads it."""
    return cast(AsyncSession, FakeSession())


def fake_sessions(made: list[FakeSession]) -> async_sessionmaker[AsyncSession]:
    """A session maker that records each session it opens, as a FakeSession."""

    @asynccontextmanager
    async def session() -> AsyncIterator[FakeSession]:
        fake = FakeSession()
        made.append(fake)
        yield fake

    return cast(async_sessionmaker[AsyncSession], session)

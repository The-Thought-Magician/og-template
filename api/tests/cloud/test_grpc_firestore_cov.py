"""The real ports of the Firestore gRPC server (app/cloud/grpc/firestore.py `ports`), without a
database: with the Google data switch off, a call and a stream are refused before any work; with the
switch on and no sign-in, a call is refused 401; and a Write stream with no requests answers
nothing. The Listen stream is given no requests and ends at once."""

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import grpc
import pytest

from app.cloud.call import Refused
from app.cloud.data import google as data_google
from app.cloud.data import google_listen
from app.cloud.data.google_names import Scope
from app.cloud.grpc import firestore as fs

GET = "/google.firestore.v1.Firestore/GetDocument"


class _Begin:
    async def __aenter__(self) -> "_Begin":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class FakeSessions:
    """Stands in for the server's session maker: a begin() with no database under it."""

    def begin(self) -> _Begin:
        return _Begin()


def _ports(monkeypatch: Any, google_data_enabled: bool) -> fs.Ports:
    monkeypatch.setattr(
        fs, "load_settings", lambda: SimpleNamespace(google_data_enabled=google_data_enabled)
    )
    return fs.ports(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()))


async def _empty() -> AsyncIterator[dict[str, Any]]:
    return
    yield  # makes this an async generator


async def test_the_real_call_port_refuses_while_the_service_is_off(monkeypatch: Any) -> None:
    ports = _ports(monkeypatch, google_data_enabled=False)
    with pytest.raises(Refused) as raised:
        await ports.run(GET, {}, {})
    assert raised.value is data_google.OFF


async def test_the_real_stream_port_refuses_a_sign_in_while_the_service_is_off(
    monkeypatch: Any,
) -> None:
    ports = _ports(monkeypatch, google_data_enabled=False)
    with pytest.raises(Refused) as raised:
        await ports.open(GET, {})
    assert raised.value is data_google.OFF


async def test_the_real_call_port_refuses_a_call_with_no_sign_in(monkeypatch: Any) -> None:
    ports = _ports(monkeypatch, google_data_enabled=True)
    with pytest.raises(Refused) as raised:
        await ports.run(GET, {}, {})
    assert raised.value.status == 401


async def test_the_real_write_port_answers_nothing_to_a_stream_with_no_requests(
    monkeypatch: Any,
) -> None:
    ports = _ports(monkeypatch, google_data_enabled=True)
    scope = Scope("key", "projects/p", None)
    answers = [item async for item in ports.write(scope, _empty())]
    assert answers == []


async def test_the_real_listen_port_ends_a_stream_with_no_requests(monkeypatch: Any) -> None:
    ports = _ports(monkeypatch, google_data_enabled=True)
    monkeypatch.setattr(
        google_listen, "load_settings", lambda: SimpleNamespace(google_data_enabled=True)
    )
    scope = Scope("key", "projects/p", None)

    async def collect() -> list[dict[str, Any]]:
        return [item async for item in ports.listen(scope, _empty())]

    assert await asyncio.wait_for(collect(), timeout=10) == []


class _AbortingContext:
    """A gRPC context whose abort ends the call, as the real one does, and keeps the status."""

    def __init__(self) -> None:
        self.code: grpc.StatusCode | None = None

    async def abort(self, code: grpc.StatusCode, details: str) -> None:
        self.code = code
        raise RuntimeError(details)


async def test_an_operation_of_a_type_the_admin_table_lacks_ends_the_call_as_internal() -> None:
    """The Any type the table lacks is a server failure, so the call ends with INTERNAL."""
    context = _AbortingContext()
    reply = {"metadata": {"@type": "type.googleapis.com/google.other.Thing"}}
    admin = fs._classes()["google.firestore.admin.v1"]
    with pytest.raises(RuntimeError):
        await fs._parsed(cast(Any, context), reply, admin["Longrunning_Operation"])
    assert context.code == grpc.StatusCode.INTERNAL

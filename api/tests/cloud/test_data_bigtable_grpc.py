"""Bigtable over gRPC, through a real in-process channel on 127.0.0.1, as the Firestore tests do.
The
handlers are the fake port of this file, so no database, sign-in or network is needed. Each refusal
has a test: a call this server does not build, a missing key prefix, the service switched off, a
database error, an answer that does not fit, and an Any of an unknown type. Message classes come
from the real tables."""

import base64
from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any, cast

import grpc
import pytest
from sqlalchemy.exc import DataError

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.data import google as data_google
from app.cloud.data import google_bigtable
from app.cloud.data import google_tables_bigtable_services as services_table
from app.cloud.data.google_names import Scope
from app.cloud.grpc import bigtable as bt

V2 = bt._classes()[bt.V2]
ADMIN = bt._classes()[bt.ADMIN]
AUTH = (("authorization", "Bearer token"),)
INSTANCE = "projects/p/instances/instance-1"
TABLE = f"{INSTANCE}/tables/t"
READ_ROWS = "/google.bigtable.v2.Bigtable/ReadRows"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


class _Begin:
    async def __aenter__(self) -> "_Begin":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class FakeSessions:
    """Stands in for the server's session maker: a begin() with no database under it."""

    def begin(self) -> _Begin:
        return _Begin()


class Fake:
    """The port a test gives the handlers. Each call is recorded; a refusal is raised when set."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str], dict[str, Any]]] = []
        self.refuse: Refused | None = None
        self.reply: Any = {}

    async def run(self, path: str, headers: Mapping[str, str], body: dict[str, Any]) -> Any:
        self.calls.append((path, headers, body))
        if self.refuse is not None:
            raise self.refuse
        return self.reply


@pytest.fixture
async def served() -> AsyncIterator[tuple[Fake, grpc.aio.Channel]]:
    fake = Fake()
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(tuple(bt.services(fake.run)))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    yield fake, channel
    await channel.close()
    await server.stop(None)


def _read_rows(channel: grpc.aio.Channel) -> Any:
    return channel.unary_stream(
        READ_ROWS,
        request_serializer=V2["ReadRowsRequest"].SerializeToString,
        response_deserializer=V2["ReadRowsResponse"].FromString,
    )


async def test_a_unary_call_sends_the_json_names_and_parses_the_answer(served: Any) -> None:
    fake, channel = served
    mutate = channel.unary_unary(
        "/google.bigtable.v2.Bigtable/MutateRow",
        request_serializer=V2["MutateRowRequest"].SerializeToString,
        response_deserializer=V2["MutateRowResponse"].FromString,
    )
    await mutate(V2["MutateRowRequest"](table_name=TABLE, row_key=b"r1"), metadata=AUTH)
    path, headers, body = fake.calls[0]
    assert path == "/google.bigtable.v2.Bigtable/MutateRow"
    assert headers["authorization"] == "Bearer token"
    assert body == {"tableName": TABLE, "rowKey": b64("r1")}


async def test_read_rows_streams_each_answer_as_one_message_with_its_chunks(served: Any) -> None:
    fake, channel = served
    fake.reply = [
        {
            "chunks": [
                {
                    "rowKey": b64("r1"),
                    "familyName": "cf",
                    "qualifier": b64("q"),
                    "timestampMicros": "1000",
                    "value": b64("v"),
                    "commitRow": True,
                }
            ]
        },
        {"lastScannedRowKey": b64("r1")},
    ]
    items = [
        item
        async for item in _read_rows(channel)(
            V2["ReadRowsRequest"](table_name=TABLE), metadata=AUTH
        )
    ]
    assert len(items) == 2
    chunk = items[0].chunks[0]
    assert chunk.row_key == b"r1"
    assert chunk.family_name.value == "cf"
    assert chunk.qualifier.value == b"q"
    assert chunk.timestamp_micros == 1000
    assert chunk.commit_row is True
    assert items[1].last_scanned_row_key == b"r1"
    assert fake.calls[0][2] == {"tableName": TABLE}


async def test_a_refusal_ends_the_call_with_the_status_of_its_code(served: Any) -> None:
    fake, channel = served
    fake.refuse = Refused("NOT_FOUND", "There is no such table.", 404)
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        [
            item
            async for item in _read_rows(channel)(
                V2["ReadRowsRequest"](table_name=TABLE), metadata=AUTH
            )
        ]
    assert raised.value.code() == grpc.StatusCode.NOT_FOUND
    assert raised.value.details() == "There is no such table."


async def test_a_refusal_with_an_unknown_code_uses_the_http_status(served: Any) -> None:
    fake, channel = served
    fake.refuse = Refused("SOMETHING_NEW", "Too many calls.", 429)
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        [
            item
            async for item in _read_rows(channel)(
                V2["ReadRowsRequest"](table_name=TABLE), metadata=AUTH
            )
        ]
    assert raised.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED


async def test_a_session_call_is_refused_before_any_work(served: Any) -> None:
    fake, channel = served
    open_table = channel.stream_stream(
        "/google.bigtable.v2.Bigtable/OpenTable",
        request_serializer=V2["SessionRequest"].SerializeToString,
        response_deserializer=V2["SessionResponse"].FromString,
    )

    async def no_requests() -> AsyncIterator[Any]:
        return
        yield  # makes this an async generator

    with pytest.raises(grpc.aio.AioRpcError) as raised:
        async for _ in open_table(no_requests(), metadata=AUTH):
            pass
    assert raised.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert raised.value.details() == bt.NOT_BUILT["OpenTable"]
    assert fake.calls == []


async def test_the_client_configuration_call_is_refused_by_name(served: Any) -> None:
    fake, channel = served
    configuration = channel.unary_unary(
        "/google.bigtable.v2.Bigtable/GetClientConfiguration",
        request_serializer=V2["GetClientConfigurationRequest"].SerializeToString,
        response_deserializer=V2["ClientConfiguration"].FromString,
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        request = V2["GetClientConfigurationRequest"](instance_name=INSTANCE)
        await configuration(request, metadata=AUTH)
    assert raised.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert raised.value.details() == bt.NOT_BUILT["GetClientConfiguration"]
    assert fake.calls == []


async def test_an_answer_that_does_not_fit_its_message_is_an_internal_failure(served: Any) -> None:
    fake, channel = served
    fake.reply = [{"chunks": [{"timestampMicros": "not a number"}]}]
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        [
            item
            async for item in _read_rows(channel)(
                V2["ReadRowsRequest"](table_name=TABLE), metadata=AUTH
            )
        ]
    assert raised.value.code() == grpc.StatusCode.INTERNAL


async def test_an_operation_response_is_packed_as_a_binary_any(served: Any) -> None:
    fake, channel = served
    fake.reply = {
        "name": f"{INSTANCE}/operations/op",
        "done": True,
        "response": {
            "@type": "type.googleapis.com/google.bigtable.admin.v2.Instance",
            "name": INSTANCE,
            "displayName": "Demo",
        },
    }
    create = channel.unary_unary(
        "/google.bigtable.admin.v2.BigtableInstanceAdmin/CreateInstance",
        request_serializer=ADMIN["CreateInstanceRequest"].SerializeToString,
        response_deserializer=ADMIN["Longrunning_Operation"].FromString,
    )
    reply = await create(
        ADMIN["CreateInstanceRequest"](parent="projects/p", instance_id="i"), metadata=AUTH
    )
    assert reply.done is True
    instance = ADMIN["Instance"]()
    assert reply.response.Unpack(instance)
    assert cast(Any, instance).display_name == "Demo"


def test_the_four_services_of_the_tables_are_built() -> None:
    assert set(services_table.SERVICES) == {
        "google.bigtable.v2.Bigtable",
        "google.bigtable.admin.v2.BigtableTableAdmin",
        "google.bigtable.admin.v2.BigtableInstanceAdmin",
        "google.iam.v1.IAMPolicy",
    }
    assert len(bt.services(cast(Any, lambda *args: None))) == 4


def test_status_uses_the_code_then_the_http_status() -> None:
    assert bt.status_of(Refused("NOT_FOUND", "x", 404)) == grpc.StatusCode.NOT_FOUND
    assert bt.status_of(Refused("NOPE", "x", 409)) == grpc.StatusCode.ALREADY_EXISTS
    assert bt.status_of(Refused("NOPE", "x", 999)) == grpc.StatusCode.UNKNOWN


def test_a_packed_any_of_an_unknown_type_is_a_server_failure() -> None:
    with pytest.raises(Refused) as raised:
        bt._packed({"@type": "type.googleapis.com/google.bigtable.admin.v2.Nope"})
    assert raised.value is data_google.INTERNAL


def test_a_packed_any_without_a_type_is_a_server_failure() -> None:
    with pytest.raises(Refused) as raised:
        bt._packed({"name": "x"})
    assert raised.value is data_google.INTERNAL


def test_no_reply_is_an_empty_message() -> None:
    assert bt._message(None, ADMIN["Longrunning_Operation"]) == ADMIN["Longrunning_Operation"]()


def _patch_sign_in(monkeypatch: Any, scope: Scope, audiences: list[str] | None = None) -> None:
    """A signed-in caller with the given scope; the database is not used."""
    monkeypatch.setattr(bt, "load_settings", lambda: SimpleNamespace(google_data_enabled=True))

    async def google_caller(call: Any, api: str) -> str:
        if audiences is not None:
            audiences.append(api)
        return "caller"

    async def caller_scope(call: Any, caller: Any) -> Scope:
        return scope

    monkeypatch.setattr(auth, "google_caller", google_caller)
    monkeypatch.setattr(data_google, "caller_scope", caller_scope)


async def test_a_call_with_the_service_off_is_refused(monkeypatch: Any) -> None:
    monkeypatch.setattr(bt, "load_settings", lambda: SimpleNamespace(google_data_enabled=False))
    with pytest.raises(Refused) as raised:
        await bt._call(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), READ_ROWS, {}, {})
    assert raised.value is data_google.OFF


async def test_a_call_from_a_key_with_no_prefix_is_denied(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", None, None))
    with pytest.raises(Refused) as raised:
        await bt._call(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), READ_ROWS, {}, {})
    assert raised.value.status == 403


async def test_the_sign_in_audience_is_bigtable_for_data_and_bigtableadmin_for_admin(
    monkeypatch: Any,
) -> None:
    audiences: list[str] = []
    _patch_sign_in(monkeypatch, Scope("key", None, INSTANCE), audiences)

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        return {}

    monkeypatch.setattr(google_bigtable, "unary", unary)
    await bt._call(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), READ_ROWS, {}, {})
    await bt._call(
        cast(Any, FakeSessions()),
        cast(Any, SimpleNamespace()),
        "/google.bigtable.admin.v2.BigtableTableAdmin/GetTable",
        {},
        {},
    )
    await bt._call(
        cast(Any, FakeSessions()),
        cast(Any, SimpleNamespace()),
        "/google.iam.v1.IAMPolicy/GetIamPolicy",
        {},
        {},
    )
    assert audiences == ["bigtable", "bigtableadmin", "bigtableadmin"]


async def test_a_signed_in_call_runs_the_unary_handler(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", None, INSTANCE))
    seen: list[tuple[str, dict[str, Any]]] = []

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        seen.append((method, request))
        return {"ok": True}

    monkeypatch.setattr(google_bigtable, "unary", unary)
    out = await bt._call(
        cast(Any, FakeSessions()),
        cast(Any, SimpleNamespace()),
        "/google.bigtable.admin.v2.BigtableTableAdmin/GetTable",
        {},
        {"name": TABLE},
    )
    assert out == {"ok": True}
    assert seen == [("GetTable", {"name": TABLE})]


async def test_a_database_error_is_a_store_refusal(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", None, INSTANCE))

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        raise DataError("select", {}, Exception("nul"))

    monkeypatch.setattr(google_bigtable, "unary", unary)
    with pytest.raises(Refused) as raised:
        await bt._call(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), READ_ROWS, {}, {})
    assert raised.value is data_google.STORE


async def test_any_other_failure_is_an_internal_refusal(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", None, INSTANCE))

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        raise KeyError("boom")

    monkeypatch.setattr(google_bigtable, "unary", unary)
    with pytest.raises(Refused) as raised:
        await bt._call(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), READ_ROWS, {}, {})
    assert raised.value is data_google.INTERNAL

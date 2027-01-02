"""Firestore over gRPC, through a real in-process channel on 127.0.0.1. The handlers are the fake
ports of this file, so no database, sign-in or network is needed. Each refusal has a test: a
refused name, an unknown code, a missing key prefix, the service switched off, a stream too long,
and a failed database call. Message classes come from the real tables."""

import base64
from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any, cast

import grpc
import pytest
from google.protobuf import empty_pb2, json_format
from sqlalchemy.exc import DataError

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.data import google as data_google
from app.cloud.data import google_firestore as firestore_unary
from app.cloud.data.google_names import Scope
from app.cloud.grpc import calls
from app.cloud.grpc import firestore as fs

V1 = fs._classes()[fs.V1]
ADMIN = fs._classes()[fs.ADMIN]
AUTH = (("authorization", "Bearer token"),)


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
    """The ports a test gives the handlers. Each call is recorded; a refusal is raised when set."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str], dict[str, Any]]] = []
        self.opened: list[tuple[str, Mapping[str, str]]] = []
        self.refuse: Refused | None = None
        self.reply: Any = {}
        self.open_refusal: Refused | None = None

    async def run(self, path: str, headers: Mapping[str, str], body: dict[str, Any]) -> Any:
        self.calls.append((path, headers, body))
        if self.refuse is not None:
            raise self.refuse
        return self.reply

    async def open_scope(self, path: str, headers: Mapping[str, str]) -> Scope:
        self.opened.append((path, headers))
        if self.open_refusal is not None:
            raise self.open_refusal
        return Scope("key", "projects/p", None)

    async def listen(
        self, scope: Scope, requests: AsyncIterator[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        async for request in requests:
            ids = [request["addTarget"]["targetId"]] if "addTarget" in request else []
            yield {"targetChange": {"targetChangeType": "ADD", "targetIds": ids}}

    async def write(
        self, scope: Scope, requests: AsyncIterator[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        step = 0
        async for request in requests:
            token = base64.b64encode(str(step).encode()).decode()
            yield {"streamId": request.get("database", "s"), "streamToken": token}
            step += 1

    def ports(self) -> fs.Ports:
        return fs.Ports(run=self.run, open=self.open_scope, listen=self.listen, write=self.write)


@pytest.fixture
async def served() -> AsyncIterator[tuple[Fake, grpc.aio.Channel]]:
    fake = Fake()
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(tuple(fs.services(fake.ports())))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    yield fake, channel
    await channel.close()
    await server.stop(None)


def _unary(channel: grpc.aio.Channel, path: str, request: type, response: type) -> Any:
    return channel.unary_unary(
        path,
        request_serializer=request.SerializeToString,
        response_deserializer=response.FromString,
    )


async def test_a_unary_call_sends_the_json_names_and_parses_the_answer(served: Any) -> None:
    fake, channel = served
    fake.reply = {
        "name": "projects/p/databases/d/documents/c/1",
        "fields": {"a": {"stringValue": "x"}},
    }
    get = _unary(
        channel,
        "/google.firestore.v1.Firestore/GetDocument",
        V1["GetDocumentRequest"],
        V1["Document"],
    )
    request = V1["GetDocumentRequest"](name="projects/p/databases/d/documents/c/1")
    reply = await get(request, metadata=AUTH)
    assert reply.name == "projects/p/databases/d/documents/c/1"
    assert reply.fields["a"].string_value == "x"
    path, headers, body = fake.calls[0]
    assert path == "/google.firestore.v1.Firestore/GetDocument"
    assert headers["authorization"] == "Bearer token"
    assert body == {"name": "projects/p/databases/d/documents/c/1"}


async def test_a_delete_answers_empty(served: Any) -> None:
    fake, channel = served
    delete = _unary(
        channel,
        "/google.firestore.v1.Firestore/DeleteDocument",
        V1["DeleteDocumentRequest"],
        empty_pb2.Empty,
    )
    request = V1["DeleteDocumentRequest"](name="projects/p/databases/d/documents/c/1")
    await delete(request, metadata=AUTH)
    assert fake.calls[0][2] == {"name": "projects/p/databases/d/documents/c/1"}


async def test_a_server_stream_sends_each_item_as_one_message(served: Any) -> None:
    fake, channel = served
    fake.reply = [{"skippedResults": 0}, {"skippedResults": 2}]
    run = channel.unary_stream(
        "/google.firestore.v1.Firestore/RunQuery",
        request_serializer=V1["RunQueryRequest"].SerializeToString,
        response_deserializer=V1["RunQueryResponse"].FromString,
    )
    request = V1["RunQueryRequest"](parent="projects/p/databases/d/documents")
    items = [item async for item in run(request, metadata=AUTH)]
    assert [item.skipped_results for item in items] == [0, 2]


async def test_a_refusal_ends_the_call_with_the_status_of_its_code(served: Any) -> None:
    fake, channel = served
    fake.refuse = Refused("NOT_FOUND", "The document does not exist.", 404)
    get = _unary(
        channel,
        "/google.firestore.v1.Firestore/GetDocument",
        V1["GetDocumentRequest"],
        V1["Document"],
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await get(V1["GetDocumentRequest"](name="x"), metadata=AUTH)
    assert raised.value.code() == grpc.StatusCode.NOT_FOUND
    assert raised.value.details() == "The document does not exist."


async def test_a_refusal_with_no_name_of_its_own_uses_the_http_status(served: Any) -> None:
    fake, channel = served
    fake.refuse = Refused("TooMany", "Slow down.", 429)
    get = _unary(
        channel,
        "/google.firestore.v1.Firestore/GetDocument",
        V1["GetDocumentRequest"],
        V1["Document"],
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await get(V1["GetDocumentRequest"](name="x"), metadata=AUTH)
    assert raised.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED


async def test_a_name_refused_by_the_rest_door_is_refused_before_any_work() -> None:
    with pytest.raises(Refused) as raised:
        await fs._call(
            cast(Any, FakeSessions()),
            cast(Any, SimpleNamespace()),
            "/google.firestore.admin.v1.FirestoreAdmin/CreateUserCreds",
            {},
            {},
        )
    assert raised.value.code == "UNIMPLEMENTED"


async def test_a_bidi_listen_answers_each_request_as_it_comes(served: Any) -> None:
    _, channel = served
    listen = channel.stream_stream(
        "/google.firestore.v1.Firestore/Listen",
        request_serializer=V1["ListenRequest"].SerializeToString,
        response_deserializer=V1["ListenResponse"].FromString,
    )

    async def requests() -> AsyncIterator[Any]:
        for target in (3, 4):
            yield json_format.ParseDict(
                {"database": "projects/p/databases/d", "addTarget": {"targetId": target}},
                V1["ListenRequest"](),
            )

    replies = listen(requests(), metadata=AUTH)
    ids = [list(reply.target_change.target_ids) async for reply in replies]
    assert ids == [[3], [4]]


async def test_a_bidi_write_answers_each_request(served: Any) -> None:
    _, channel = served
    write = channel.stream_stream(
        "/google.firestore.v1.Firestore/Write",
        request_serializer=V1["WriteRequest"].SerializeToString,
        response_deserializer=V1["WriteResponse"].FromString,
    )

    async def requests() -> AsyncIterator[Any]:
        for _ in range(2):
            yield V1["WriteRequest"](database="projects/p/databases/d")

    replies = [reply.stream_token async for reply in write(requests(), metadata=AUTH)]
    assert replies == [b"0", b"1"]


async def test_a_stream_that_opens_refused_ends_with_its_status(served: Any) -> None:
    fake, channel = served
    fake.open_refusal = Refused("PERMISSION_DENIED", "This key may not use that name.", 403)
    write = channel.stream_stream(
        "/google.firestore.v1.Firestore/Write",
        request_serializer=V1["WriteRequest"].SerializeToString,
        response_deserializer=V1["WriteResponse"].FromString,
    )

    async def requests() -> AsyncIterator[Any]:
        yield V1["WriteRequest"](database="projects/p/databases/d")

    with pytest.raises(grpc.aio.AioRpcError) as raised:
        async for _ in write(requests(), metadata=AUTH):
            pass
    assert raised.value.code() == grpc.StatusCode.PERMISSION_DENIED


async def test_a_stream_with_too_many_messages_is_refused(served: Any, monkeypatch: Any) -> None:
    _, channel = served
    monkeypatch.setattr(calls, "MAX_STREAM_MESSAGES", 1)
    write = channel.stream_stream(
        "/google.firestore.v1.Firestore/Write",
        request_serializer=V1["WriteRequest"].SerializeToString,
        response_deserializer=V1["WriteResponse"].FromString,
    )

    async def requests() -> AsyncIterator[Any]:
        for _ in range(2):
            yield V1["WriteRequest"](database="projects/p/databases/d")

    with pytest.raises(grpc.aio.AioRpcError) as raised:
        async for _ in write(requests(), metadata=AUTH):
            pass
    assert raised.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED


async def test_an_answer_that_does_not_fit_its_message_is_an_internal_failure(served: Any) -> None:
    fake, channel = served
    fake.reply = {"name": 5}
    get = _unary(
        channel,
        "/google.firestore.v1.Firestore/GetDocument",
        V1["GetDocumentRequest"],
        V1["Document"],
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        await get(V1["GetDocumentRequest"](name="x"), metadata=AUTH)
    assert raised.value.code() == grpc.StatusCode.INTERNAL


def test_the_services_are_the_two_the_tables_name() -> None:
    assert len(fs.grpc_handlers(cast(Any, FakeSessions()), cast(Any, SimpleNamespace()))) == 2


def test_a_packed_any_of_an_unknown_type_is_a_server_failure() -> None:
    with pytest.raises(Refused) as raised:
        fs._packed({"@type": "type.googleapis.com/google.other.Thing"})
    assert raised.value is data_google.INTERNAL


def test_a_packed_any_without_a_type_is_a_server_failure() -> None:
    with pytest.raises(Refused):
        fs._packed("not an object")


def test_message_packs_each_any_field_and_parses_the_rest() -> None:
    url = "type.googleapis.com/google.firestore.admin.v1.Index"
    reply = {"name": "n", "response": {"@type": url}}
    message = fs._message(reply, ADMIN["Longrunning_Operation"])
    loose = cast(Any, message)
    assert loose.name == "n"
    assert loose.response.type_url == url
    assert loose.response.Unpack(ADMIN["Index"]())


def test_message_of_no_reply_is_empty() -> None:
    assert fs._message(None, empty_pb2.Empty) == empty_pb2.Empty()


def test_each_refusal_code_has_its_status() -> None:
    assert fs.status_of(Refused("ABORTED", "x", 409)) == grpc.StatusCode.ABORTED
    assert fs.status_of(Refused("Odd", "x", 404)) == grpc.StatusCode.NOT_FOUND
    assert fs.status_of(Refused("Odd", "x", 418)) == grpc.StatusCode.UNKNOWN


def test_an_update_copies_its_name_up_for_the_handler() -> None:
    body = {"database": {"name": "projects/p/databases/d"}}
    assert fs._adapt("UpdateDatabase", body) == {**body, "name": "projects/p/databases/d"}
    assert fs._adapt("UpdateDatabase", {}) == {"name": ""}
    assert fs._adapt("UpdateField", {"field": {"name": "f"}})["name"] == "f"
    assert fs._adapt("UpdateField", {})["name"] == ""
    assert fs._adapt("UpdateBackupSchedule", {"backupSchedule": {"name": "s"}})["name"] == "s"
    assert fs._adapt("UpdateBackupSchedule", {})["name"] == ""
    assert fs._adapt("GetDatabase", {"name": "d"}) == {"name": "d"}


async def test_a_call_with_the_service_off_is_refused(monkeypatch: Any) -> None:
    monkeypatch.setattr(fs, "load_settings", lambda: SimpleNamespace(google_data_enabled=False))
    with pytest.raises(Refused) as raised:
        await fs._call(
            cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), "/p.S/GetDocument", {}, {}
        )
    assert raised.value is data_google.OFF


async def test_a_call_from_a_key_with_no_prefix_is_denied(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", None, None))
    with pytest.raises(Refused) as raised:
        await fs._call(
            cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), "/p.S/GetDocument", {}, {}
        )
    assert raised.value.status == 403


async def test_a_signed_in_call_runs_the_unary_handler(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", "projects/p", None))
    seen: list[tuple[str, dict[str, Any]]] = []

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        seen.append((method, request))
        return {"ok": True}

    monkeypatch.setattr(firestore_unary, "unary", unary)
    out = await fs._call(
        cast(Any, FakeSessions()),
        cast(Any, SimpleNamespace()),
        "/p.S/Commit",
        {},
        {"database": "d"},
    )
    assert out == {"ok": True}
    assert seen == [("Commit", {"database": "d"})]


async def test_a_database_error_is_a_store_refusal(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", "projects/p", None))

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        raise DataError("select", {}, Exception("nul"))

    monkeypatch.setattr(firestore_unary, "unary", unary)
    with pytest.raises(Refused) as raised:
        await fs._call(
            cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), "/p.S/Commit", {}, {}
        )
    assert raised.value is data_google.STORE


async def test_any_other_failure_is_an_internal_refusal(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", "projects/p", None))

    async def unary(call: Any, scope: Scope, method: str, request: dict[str, Any]) -> Any:
        raise KeyError("boom")

    monkeypatch.setattr(firestore_unary, "unary", unary)
    with pytest.raises(Refused) as raised:
        await fs._call(
            cast(Any, FakeSessions()), cast(Any, SimpleNamespace()), "/p.S/Commit", {}, {}
        )
    assert raised.value is data_google.INTERNAL


async def test_a_stream_opens_with_the_same_sign_in(monkeypatch: Any) -> None:
    _patch_sign_in(monkeypatch, Scope("key", "projects/p", None))
    scope = await fs._open(
        cast(Any, FakeSessions()),
        cast(Any, SimpleNamespace()),
        "/p.S/Listen",
        {"authorization": "x"},
    )
    assert scope.firestore_prefix == "projects/p"


def _patch_sign_in(monkeypatch: Any, scope: Scope) -> None:
    """A signed-in caller with the given scope; the database is not used."""
    monkeypatch.setattr(fs, "load_settings", lambda: SimpleNamespace(google_data_enabled=True))

    async def google_caller(call: Any, api: str) -> str:
        return "caller"

    async def caller_scope(call: Any, caller: Any) -> Scope:
        return scope

    monkeypatch.setattr(auth, "google_caller", google_caller)
    monkeypatch.setattr(data_google, "caller_scope", caller_scope)

"""The gRPC bridge to a part's REST answer: one call runs in one transaction, its JSON reply is
returned, a refusal is raised as it is, a value Postgres cannot store is the store refusal, and any
other crash is the internal refusal, logged by its type only. A gRPC call's path becomes the REST
call its form names, with the metadata of the gRPC call. The message of a reply packs its Any
fields from the classes the caller names. No database and no server: the sessions are a stub."""

import logging
from collections.abc import Mapping
from typing import Any, cast

import pytest
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.grpc import messages, rest

STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
BOX = messages.build(
    "pkg.rest_tests",
    "rest_tests.proto",
    {
        "Box": [("name", 1, "string"), ("payload", 2, "message google.protobuf.Any")],
        "Inner": [("x", 1, "int64")],
    },
)


class _Transaction:
    async def __aenter__(self) -> AsyncSession:
        return cast(AsyncSession, object())

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Sessions:
    """Stands for the server's session maker: each `begin` is one transaction."""

    def begin(self) -> _Transaction:
        return _Transaction()


def _x(value: bytes) -> int:
    """The x of an Inner message packed in an Any."""
    inner: Any = BOX["Inner"].FromString(value)
    return int(inner.x)


def _sessions() -> Any:
    return _Sessions()


def _reply(value: bytes) -> Any:
    async def serve(call: Call) -> Response:
        del call
        return Response(value)

    return serve


def _refusing(refused: Exception) -> Any:
    async def serve(call: Call) -> Response:
        del call
        raise refused

    return serve


async def test_run_returns_the_json_reply_of_the_answer() -> None:
    reply = await rest.run(
        _sessions(),
        cast(Any, None),
        _reply(b'{"name": "gateway-1"}'),
        method="GET",
        raw_path="/v1/x",
        query="",
        headers={},
        body={},
        store=STORE,
        internal=INTERNAL,
    )
    assert reply == {"name": "gateway-1"}


async def test_run_of_an_empty_answer_is_an_empty_reply() -> None:
    reply = await rest.run(
        _sessions(),
        cast(Any, None),
        _reply(b""),
        method="DELETE",
        raw_path="/v1/x",
        query="",
        headers={},
        body={},
        store=STORE,
        internal=INTERNAL,
    )
    assert reply == {}


async def test_run_raises_a_refusal_of_the_answer_unchanged() -> None:
    refused = Refused("NOT_FOUND", "No gateway has this name.", 404)
    with pytest.raises(Refused) as raised:
        await rest.run(
            _sessions(),
            cast(Any, None),
            _refusing(refused),
            method="GET",
            raw_path="/v1/x",
            query="",
            headers={},
            body={},
            store=STORE,
            internal=INTERNAL,
        )
    assert raised.value is refused


async def test_run_of_a_value_postgres_cannot_store_is_the_store_refusal() -> None:
    error = DataError("INSERT", {}, Exception("NUL character"))
    with pytest.raises(Refused) as raised:
        await rest.run(
            _sessions(),
            cast(Any, None),
            _refusing(error),
            method="POST",
            raw_path="/v1/x",
            query="",
            headers={},
            body={},
            store=STORE,
            internal=INTERNAL,
        )
    assert raised.value is STORE


async def test_run_of_a_crash_is_the_internal_refusal_and_logs_only_its_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "a value that a database error would quote"
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        with pytest.raises(Refused) as raised:
            await rest.run(
                _sessions(),
                cast(Any, None),
                _refusing(RuntimeError(secret)),
                method="GET",
                raw_path="/v1/x",
                query="",
                headers={},
                body={},
                store=STORE,
                internal=INTERNAL,
            )
    assert raised.value is INTERNAL
    assert "RuntimeError" in caplog.text
    assert secret not in caplog.text


async def test_invoke_sends_the_form_of_the_gRPC_call_with_its_metadata() -> None:
    seen: dict[str, Any] = {}

    def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
        seen["path"] = path
        return "GET", "/v1/projects/p/locations/l/gateways/g", "view=BASIC", {"k": body["k"]}

    async def serve(call: Call) -> Response:
        seen["method"] = call.request.method
        seen["raw_path"] = call.request.raw_path
        seen["query"] = call.request.query
        seen["headers"] = dict(call.request.headers)
        seen["body"] = call.request.body
        return Response(b'{"ok": true}')

    grpc_invoke = rest.invoke(
        _sessions(), cast(Any, None), form, serve, store=STORE, internal=INTERNAL
    )
    reply = await grpc_invoke(
        "/google.cloud.apigateway.v1.ApiGatewayService/GetGateway",
        {"authorization": "Bearer t"},
        {"k": "v"},
    )
    assert reply == {"ok": True}
    assert seen["path"] == "/google.cloud.apigateway.v1.ApiGatewayService/GetGateway"
    assert seen["method"] == "GET"
    assert seen["raw_path"] == "/v1/projects/p/locations/l/gateways/g"
    assert seen["query"] == "view=BASIC"
    assert seen["headers"] == {"authorization": "Bearer t"}
    assert seen["body"] == b'{"k": "v"}'


def test_message_packs_an_any_field_from_its_type_url_and_parses_the_rest() -> None:
    box = BOX["Box"]
    message: Any = rest.message_of(
        {
            "name": "first",
            "payload": {"@type": "type.googleapis.com/pkg.rest_tests.Inner", "x": "7"},
        },
        box,
        {"payload": BOX["Inner"]},
    )
    assert message.name == "first"
    assert message.payload.type_url == "type.googleapis.com/pkg.rest_tests.Inner"
    assert _x(message.payload.value) == 7


def test_message_names_an_any_field_by_its_class_when_the_object_has_no_type() -> None:
    message: Any = rest.message_of({"payload": {"x": "9"}}, BOX["Box"], {"payload": BOX["Inner"]})
    assert message.payload.type_url == "type.googleapis.com/pkg.rest_tests.Inner"
    assert _x(message.payload.value) == 9


def test_message_leaves_an_any_field_with_no_class_or_no_object_empty() -> None:
    no_class: Any = rest.message_of({"payload": {"x": "1"}}, BOX["Box"], {})
    assert no_class.payload.type_url == ""
    not_an_object: Any = rest.message_of({"payload": "text"}, BOX["Box"], {"payload": BOX["Inner"]})
    assert not_an_object.payload.type_url == ""
    absent: Any = rest.message_of({}, BOX["Box"], {"payload": BOX["Inner"]})
    assert absent.payload.type_url == ""

"""The monitor's door and its gRPC entry points: a call that is not a monitor call is refused, a
value Postgres cannot store is refused in the part's words, an unexpected failure is answered
without its message, and a gRPC caller gets the same answer as the HTTP door gets."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.requests import Request as HttpRequest

from app import config
from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.monitor import call_json, google, grpc_handlers, oracle, serve
from app.cloud.monitor.common import Stream

from .test_monitor_oracle_http import (
    COMP,
    LOGS,
    MONITOR_PATH,
    at,
    make_alarm,
    monitor_api,  # noqa: F401 (the fixture is used by name)
    seed_topic,
)
from .topics_oracle_support import Api, oracle_app, signed  # noqa: F401 (the fixture is used by name)


async def test_serve_is_only_for_monitor_calls(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/other",
        "raw_path": b"/v1/other",
        "query_string": b"",
        "headers": [],
    }
    with pytest.raises(ValueError, match="serve is only for monitor calls"):
        await serve(HttpRequest(scope), "rid", oracle_app.state.sessions, cloud_settings)


async def test_a_value_postgres_cannot_store_is_refused_as_a_bad_value(monitor_api: Api) -> None:
    reply = await monitor_api.send(
        "POST", f"{LOGS}/logGroups", {"compartmentId": COMP, "displayName": "bad\u0000name"}
    )
    assert reply.status_code == 400
    assert reply.json()["code"] == "InvalidParameter"


async def test_an_unexpected_failure_is_logged_by_type_and_answered_without_its_message(
    monitor_api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(call: Any) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(auth, "oracle_caller", broken)
    reply = await monitor_api.send(
        "POST", f"{LOGS}/logGroups", {"compartmentId": COMP, "displayName": "app"}
    )
    assert reply.status_code == 500
    assert reply.json()["code"] == "InternalServerError"
    assert "secret detail" not in reply.text
    assert "monitor call failed: RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


async def test_a_grpc_call_gets_the_object_the_door_gives(
    monitor_api: Api, oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    body = {"compartmentId": COMP, "displayName": "from-grpc"}
    headers = signed(
        monitor_api.private,
        monitor_api.key,
        "POST",
        f"{LOGS}/logGroups",
        json.dumps(body).encode("utf-8"),
    )
    answer = await call_json(
        f"{LOGS}/logGroups",
        headers,
        body,
        request_id="grpc-1",
        sessions=oracle_app.state.sessions,
        settings=cloud_settings,
    )
    assert answer["displayName"] == "from-grpc"


async def test_a_part_refusal_reaches_a_grpc_caller_in_the_parts_words(
    monitor_api: Api, oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    body = {"timeSuppressFrom": "not-a-time", "timeSuppressUntil": at(5)}
    target = f"{MONITOR_PATH}/alarmSuppressions"
    headers = signed(
        monitor_api.private, monitor_api.key, "POST", target, json.dumps(body).encode("utf-8")
    )
    with pytest.raises(Refused) as caught:
        await call_json(
            target,
            headers,
            body,
            request_id="grpc-2",
            sessions=oracle_app.state.sessions,
            settings=cloud_settings,
        )
    assert caught.value.status == 400
    assert caught.value.message == "timeSuppressFrom must be an RFC 3339 time."


async def test_a_streamed_answer_is_refused_to_a_grpc_caller(
    oracle_app: FastAPI, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"unused"

    async def streamed(call: Any) -> Stream:
        return Stream(status=200, headers={}, media_type="text/plain", chunks=chunks())

    monkeypatch.setattr(oracle, "answer", streamed)
    with pytest.raises(Refused) as caught:
        await call_json(
            f"{LOGS}/logGroups",
            {},
            {},
            request_id="grpc-3",
            sessions=oracle_app.state.sessions,
            settings=cloud_settings,
        )
    assert caught.value.code == "InvalidOperation"
    assert caught.value.status == 400


async def test_a_reply_that_is_not_an_object_is_answered_as_an_empty_object(
    monitor_api: Api, oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    alarm = await make_alarm(monitor_api)
    target = f"{MONITOR_PATH}/alarms/{alarm['id']}/actions/summarizeAlarmSuppressionHistory"
    headers = signed(monitor_api.private, monitor_api.key, "POST", target, b"{}")
    answer = await call_json(
        target,
        headers,
        {},
        request_id="grpc-4",
        sessions=oracle_app.state.sessions,
        settings=cloud_settings,
    )
    assert answer == {}


async def test_each_grpc_part_is_handed_a_call_that_runs_the_json_door(
    oracle_app: FastAPI, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed: dict[str, Any] = {}

    def services(invoke: Any) -> list[str]:
        handed["invoke"] = invoke
        return ["handler"]

    monkeypatch.setattr(google, "grpc_services", services)
    assert grpc_handlers(oracle_app.state.sessions, cloud_settings) == ["handler"]
    with pytest.raises(Refused) as caught:
        await handed["invoke"]("/no/such/call", {}, {})
    assert caught.value.status == 404

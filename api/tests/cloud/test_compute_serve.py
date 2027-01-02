"""The two entry points of the compute package, as the server calls them: `compute.serve` hands a
call to its cloud's part, and `registry_serve.serve` hands a registry call to its cloud. A
stand-in part takes the place of a cloud here, so each route of the entry point is checked on
its own. The clouds' own answers are tested in their own files."""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import DataError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from app.cloud import compute
from app.cloud.call import Call, Refused
from app.cloud.compute import google_gen1_calls, registry_serve
from app.cloud.compute.settings_registry import registry_settings
from app.config import Settings

METHODS = ["GET", "POST"]


class FakePart:
    """A cloud's part as the entry points see it: its claim, its answer, and its refusals."""

    STORE = Refused("STORE", "The store failed.", 500)
    INTERNAL = Refused("INTERNAL", "The server failed.", 500)

    def __init__(self, answer: Callable[[Call], Awaitable[object]]) -> None:
        self._answer = answer

    def matches(self, raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
        return "/fake" in raw_path

    async def answer(self, call: Call) -> object:
        return await self._answer(call)

    def render(self, refused: Refused, request_id: str) -> Response:
        return PlainTextResponse(f"{refused.code}: {refused.message}", refused.status)


@pytest.fixture
async def door(cloud: FastAPI, cloud_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    sessions = cloud.state.sessions

    async def by_compute(request: Request) -> Response:
        response = await compute.serve(request, "req-test", sessions, cloud_settings)
        assert response is not None, "the fake part answers every /fake call"
        return response

    async def by_registry(request: Request) -> Response:
        return await registry_serve.serve(request, "req-test", sessions, cloud_settings)

    app = Starlette(
        routes=[
            Route("/cloud/{path:path}", by_registry, methods=METHODS),
            Route("/{path:path}", by_compute, methods=METHODS),
        ]
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def answering(monkeypatch: pytest.MonkeyPatch, answer: Callable[[Call], Awaitable[object]]) -> None:
    monkeypatch.setattr(compute, "PARTS", (FakePart(answer),))


async def test_a_compute_call_is_answered_by_its_part(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def answer(call: Call) -> object:
        assert call.request.method == "GET"
        return PlainTextResponse("answered")

    answering(monkeypatch, answer)
    response = await door.get("/fake/x")
    assert response.status_code == 200 and response.text == "answered"


async def test_a_pending_first_gen_call_is_finished_after_its_transaction(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def answer(call: Call) -> object:
        return google_gen1_calls.Pending(run_id="run-1", seconds=1.0, webhook=False)

    async def finish(
        pending: google_gen1_calls.Pending, sessions: object, request_id: str
    ) -> Response:
        return PlainTextResponse(f"finished {pending.run_id} {request_id}")

    answering(monkeypatch, answer)
    monkeypatch.setattr(google_gen1_calls, "finish", finish)
    response = await door.get("/fake/x")
    assert response.text == "finished run-1 req-test"


async def test_a_refusal_of_a_part_is_rendered_by_the_part(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def answer(call: Call) -> object:
        raise Refused("Nope", "plain words", 409)

    answering(monkeypatch, answer)
    response = await door.get("/fake/x")
    assert response.status_code == 409 and response.text == "Nope: plain words"


async def test_a_bad_value_and_an_unexpected_error_are_rendered_without_detail(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def bad_value(call: Call) -> object:
        raise DataError("INSERT", {}, Exception("nul"))

    answering(monkeypatch, bad_value)
    stored = await door.get("/fake/x")
    assert stored.status_code == 500 and stored.text == "STORE: The store failed."

    async def crash(call: Call) -> object:
        raise RuntimeError("secret detail")

    answering(monkeypatch, crash)
    crashed = await door.get("/fake/x")
    assert crashed.status_code == 500 and crashed.text == "INTERNAL: The server failed."
    assert "secret detail" not in crashed.text


async def test_a_registry_call_goes_to_the_registry_and_is_off_by_default(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REGISTRY_ENABLED", raising=False)
    registry_settings.cache_clear()
    response = await door.get("/v2/team/app/tags/list")
    assert response.status_code == 404
    assert "off" in response.json()["errors"][0]["message"]
    registry_settings.cache_clear()


async def test_a_call_that_no_part_claims_is_not_served(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "raw_path": b"/nothing",
            "query_string": b"",
            "headers": [],
        }
    )
    with pytest.raises(ValueError):
        await compute.serve(request, "req-test", cloud.state.sessions, cloud_settings)


def cloud_answering(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[Call], Awaitable[object]]
) -> None:
    monkeypatch.setattr(registry_serve, "CLOUDS", (FakePart(answer),))


async def test_a_registry_cloud_call_is_answered_by_its_cloud(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def answer(call: Call) -> object:
        return PlainTextResponse("cloud answered")

    cloud_answering(monkeypatch, answer)
    response = await door.get("/cloud/fake/x")
    assert response.text == "cloud answered"


async def test_a_registry_cloud_refusal_and_errors_are_rendered_by_the_cloud(
    door: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(call: Call) -> object:
        raise Refused("Nope", "plain words", 409)

    cloud_answering(monkeypatch, refuse)
    refused = await door.get("/cloud/fake/x")
    assert refused.status_code == 409 and refused.text == "Nope: plain words"

    async def bad_value(call: Call) -> object:
        raise DataError("INSERT", {}, Exception("nul"))

    cloud_answering(monkeypatch, bad_value)
    stored = await door.get("/cloud/fake/x")
    assert stored.text == "STORE: The store failed."

    async def crash(call: Call) -> object:
        raise RuntimeError("secret detail")

    cloud_answering(monkeypatch, crash)
    crashed = await door.get("/cloud/fake/x")
    assert crashed.text == "INTERNAL: The server failed."
    assert "secret detail" not in crashed.text


async def test_a_registry_call_no_cloud_claims_is_not_served(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "raw_path": b"/nothing",
            "query_string": b"",
            "headers": [],
        }
    )
    with pytest.raises(ValueError):
        await registry_serve.serve(request, "req-test", cloud.state.sessions, cloud_settings)

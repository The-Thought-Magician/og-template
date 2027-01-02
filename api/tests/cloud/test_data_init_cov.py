"""The door of the data services: `serve` answers only a data call, leaves a regional Firestore
backup with no API host to Secret Manager, gives a name that Postgres cannot keep a plain refusal,
and answers an unexpected failure with a 500 that names no detail and logs only its type."""

import logging

import pytest
from fastapi import FastAPI
from starlette.requests import Request as HttpRequest
from starlette.responses import Response
from starlette.types import Message

from app.cloud.data import claims, oracle, serve
from app.config import Settings

from .test_data_oracle_borneo import COMPARTMENT, KEY, Borneo, borneo  # noqa: F401
from .test_data_oracle_review import send


def request_of(method: str, raw_path: str, query: str = "") -> HttpRequest:
    scope = {
        "type": "http",
        "method": method,
        "path": raw_path,
        "raw_path": raw_path.encode(),
        "query_string": query.encode(),
        "headers": [],
    }

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    return HttpRequest(scope, receive)


async def test_serve_is_only_for_a_data_call(cloud: FastAPI, cloud_settings: Settings) -> None:
    assert not claims("/v1/projects/p/secrets", "", {})
    with pytest.raises(ValueError, match="serve is only for data calls"):
        await serve(
            request_of("GET", "/v1/projects/p/secrets"),
            "rid",
            cloud.state.sessions,
            cloud_settings,
        )


async def test_a_backup_of_our_region_with_no_api_host_is_left_to_secrets(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    path = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/backups/b"
    assert claims(path, "", {})
    answer = await serve(request_of("GET", path), "rid", cloud.state.sessions, cloud_settings)
    assert answer is None


async def test_a_backup_of_another_region_is_answered_by_the_data_part(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    path = "/v1/projects/p/locations/elsewhere-1/backups/b"
    answer = await serve(request_of("GET", path), "rid", cloud.state.sessions, cloud_settings)
    assert isinstance(answer, Response)


async def test_a_name_postgres_cannot_keep_is_refused_as_a_store_error(borneo: Borneo) -> None:
    got = await send(
        borneo,
        KEY,
        borneo.private,
        "GET",
        f"/20190828/tables/a%00b?compartmentId={COMPARTMENT}",
    )
    assert got.status_code == 400, got.text
    assert got.json() == {
        "code": "InvalidParameter",
        "message": "A value holds a character that cannot be stored.",
    }


async def test_an_unexpected_failure_is_a_500_that_names_no_detail(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(call: object) -> Response:
        raise RuntimeError("the secret detail of a database row")

    monkeypatch.setattr(oracle, "answer", broken)
    path = "/20190828/tables/users"
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        answer = await serve(
            request_of("GET", path, f"compartmentId={COMPARTMENT}"),
            "rid-1",
            cloud.state.sessions,
            cloud_settings,
        )
    assert answer is not None
    assert answer.status_code == 500
    assert answer.headers["opc-request-id"] == "rid-1"
    assert b"The server failed. Try again." in answer.body
    assert b"secret detail" not in answer.body
    assert "data call failed: RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text

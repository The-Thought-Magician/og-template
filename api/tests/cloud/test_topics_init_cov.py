"""The topics door: a call no cloud claims is refused as a misuse, and a failure inside a cloud is
answered in that cloud's shape. Only the type of an unexpected error reaches the log, never its
text. The cloud's answer is replaced by the test, so no real service is called."""

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import DataError
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app import config
from app.cloud import topics
from app.cloud.server import create_app
from app.cloud.topics import amazon
from tests.reset import empty_tables

from .test_topics_base import SNS

FORM = b"Action=ListTopics"


@pytest.fixture
async def app(tables: None, cloud_settings: config.Settings) -> AsyncIterator[FastAPI]:
    built = create_app(cloud_settings)
    async with built.state.sessions.begin() as session:
        await empty_tables(session)
    yield built


def request_for(raw_path: str, headers: dict[str, str], body: bytes = FORM) -> HttpRequest:
    """A request as the server builds it: the raw path and query, the headers, and the body."""
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": raw_path,
        "raw_path": raw_path.encode(),
        "query_string": b"",
        "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    return HttpRequest(scope, receive)


async def serve_sns(app: FastAPI, settings: config.Settings) -> Response:
    return await topics.serve(request_for("/", SNS), "request-1", app.state.sessions, settings)


async def test_serve_refuses_a_call_that_no_cloud_claims(
    app: FastAPI, cloud_settings: config.Settings
) -> None:
    unclaimed = request_for("/v1/projects/p1/secrets", {"authorization": "Bearer t"})
    with pytest.raises(ValueError, match="only for topic calls"):
        await topics.serve(unclaimed, "request-1", app.state.sessions, cloud_settings)


async def test_an_unexpected_error_is_answered_as_a_failure_and_only_its_type_is_logged(
    app: FastAPI,
    cloud_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def leaks(_call: object) -> Response:
        raise RuntimeError("the secret is hunter2")

    monkeypatch.setattr(amazon, "answer", leaks)
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        reply = await serve_sns(app, cloud_settings)
    assert reply.status_code == 500
    assert b"InternalFailure" in reply.body
    assert "topic call failed: RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


async def test_a_value_the_database_refuses_is_answered_as_a_bad_request(
    app: FastAPI,
    cloud_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused_by_postgres(_call: object) -> Response:
        raise DataError("INSERT", {}, Exception("invalid byte sequence"))

    monkeypatch.setattr(amazon, "answer", refused_by_postgres)
    reply = await serve_sns(app, cloud_settings)
    assert reply.status_code == 400
    assert b"A value holds a character that cannot be stored." in reply.body

"""The network door: what a failed routing round keeps, what a call answers when its work fails in
the database or otherwise, and the refusal of a path that no cloud claims. The tests of the
clouds' own calls are in their files; here the failures are put in by monkeypatching the one
function that does the work, and each test reads what the door answers or what the proxy keeps."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import DataError, IntegrityError
from starlette.requests import Request as HttpRequest

from app.cloud.network import Network, amazon, proxy, serve, tick
from app.config import Settings

from .conftest import Aws


@pytest.fixture
def kept() -> Iterator[None]:
    """The proxy's routing before and after a test: it is put back as it was."""
    proxy.apply(proxy.Config(gateways={"kept/dev": ()}))
    yield
    proxy.apply(proxy.Config())


def refusing_answer(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    async def answer(call: object) -> None:
        raise error

    monkeypatch.setattr(amazon, "answer", answer)


async def test_a_clash_keeps_the_routing_that_was_there(
    cloud: FastAPI,
    cloud_settings: Settings,
    kept: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def clashing(session: object, settings: object) -> proxy.Config:
        raise proxy.Clash("Two network parts route one gateway name.")

    monkeypatch.setattr("app.cloud.network.routing", clashing)
    await tick(cloud.state.sessions, cloud_settings, Network())
    assert "kept/dev" in proxy._config.gateways
    assert "two parts route one name" in caplog.text


async def test_another_failure_in_the_routing_keeps_it_and_logs_only_its_type(
    cloud: FastAPI,
    cloud_settings: Settings,
    kept: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(session: object, settings: object) -> proxy.Config:
        raise RuntimeError("a detail that must not be logged")

    monkeypatch.setattr("app.cloud.network.routing", broken)
    await tick(cloud.state.sessions, cloud_settings, Network())
    assert "kept/dev" in proxy._config.gateways
    assert "network routing not changed: RuntimeError" in caplog.text
    assert "must not be logged" not in caplog.text


async def test_serve_refuses_a_path_that_no_cloud_claims(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/nothing",
        "raw_path": b"/nothing",
        "query_string": b"",
        "headers": [],
    }
    http = HttpRequest(scope)
    with pytest.raises(ValueError, match="only for network calls"):
        await serve(http, "rid", cloud.state.sessions, cloud_settings)


async def test_a_value_the_database_will_not_store_is_refused_in_the_cloud_words(
    aws: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing_answer(monkeypatch, DataError("insert", None, Exception("NUL")))
    response = await aws.send("GET", "/restapis", b"", {}, "apigateway")
    assert response.status_code == amazon.STORE.status
    assert amazon.STORE.message in response.text


async def test_a_write_that_lost_a_race_is_a_conflict_to_try_again(
    aws: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing_answer(monkeypatch, IntegrityError("insert", None, Exception("duplicate")))
    response = await aws.send("GET", "/restapis", b"", {}, "apigateway")
    assert response.status_code == amazon.CONFLICT.status
    assert amazon.CONFLICT.message in response.text


async def test_any_other_failure_is_internal_and_logs_only_its_type(
    aws: Aws, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    refusing_answer(monkeypatch, RuntimeError("a detail that must not be logged"))
    response = await aws.send("GET", "/restapis", b"", {}, "apigateway")
    assert response.status_code == amazon.INTERNAL.status
    assert amazon.INTERNAL.message in response.text
    assert "network call failed: RuntimeError" in caplog.text
    assert "must not be logged" not in caplog.text

"""The Azure SQL entry and its ARM helpers: a sku that is empty or not an object, an address that
is not one of ours, and the two failures of a call, a value the database refuses and any other
failure. The database's own answers are stood in for by monkeypatching the one call that runs the
operation, and the requests are real Starlette requests."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.exc import DataError
from starlette.requests import Request as HttpRequest

from app.cloud.call import Call, Refused, Request
from app.cloud.sql import azure, azure_arm


class _Begin:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Sessions:
    def begin(self) -> _Begin:
        return _Begin()


def _http(path: str) -> HttpRequest:
    scope = {
        "type": "http",
        "method": "PUT",
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    return HttpRequest(scope, receive)


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SQL_AZURE_ENABLED", "true")
    yield


def test_an_empty_sku_is_an_empty_object_and_a_sku_object_is_kept() -> None:
    assert azure_arm.sku_of(None) == {}
    assert azure_arm.sku_of({"name": "Standard_B1ms"}) == {"name": "Standard_B1ms"}


def test_a_sku_that_is_not_an_object_is_a_bad_request() -> None:
    with pytest.raises(Refused) as refused:
        azure_arm.sku_of("Standard_B1ms")
    assert refused.value.code == "InvalidRequestContent"
    assert "must be a JSON object" in refused.value.message


async def test_an_address_that_is_not_azure_sql_is_refused_once_the_part_is_on(
    enabled: None,
) -> None:
    request = Request(
        method="GET",
        raw_path="/subscriptions/x/other",
        query="",
        headers={},
        body=b"",
        request_id="r1",
    )
    with pytest.raises(Refused) as refused:
        await azure.answer(Call(request, cast(Any, None), cast(Any, None), datetime.now(UTC)))
    assert refused.value.code == "InvalidUri"
    assert refused.value.status == 400


async def test_a_value_the_database_refuses_is_the_invalid_request_answer(
    enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(call: object) -> None:
        raise DataError("INSERT", {}, Exception("nul"))

    monkeypatch.setattr(azure, "answer", refused)
    response = await azure.serve(
        _http(
            "/subscriptions/x/resourceGroups/rg/providers/Microsoft.DBforPostgreSQL/flexibleServers/a"
        ),
        "r2",
        cast(azure.Sessions, _Sessions()),
        cast(Any, None),
    )
    assert response.status_code == 400
    assert b"InvalidRequestContent" in response.body


async def test_any_other_failure_is_a_500_that_logs_only_its_type(
    enabled: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(call: object) -> None:
        raise RuntimeError("the password 4242 is here")

    monkeypatch.setattr(azure, "answer", broken)
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        response = await azure.serve(
            _http(
                "/subscriptions/x/resourceGroups/rg/providers/Microsoft.DBforPostgreSQL/flexibleServers/a"
            ),
            "r3",
            cast(azure.Sessions, _Sessions()),
            cast(Any, None),
        )
    assert response.status_code == 500
    assert b"InternalServerError" in response.body
    logged = [
        record.getMessage() for record in caplog.records if "sql call failed" in record.message
    ]
    assert logged == ["sql call failed: RuntimeError"]

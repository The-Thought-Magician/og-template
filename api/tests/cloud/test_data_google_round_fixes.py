"""Regression tests for the data join: a query name that is both a value and a field, an impossible
RFC 3339 date, a stale etag on an authorized view, and the keys' own queue options. None needs a
database or a network; the sessions and the settings are made here.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from app.cloud import keys
from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.data import google as rest
from app.cloud.data import google_bt_views as views
from app.cloud.data.google_values import micros_of


class _Session:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)


def test_a_date_that_does_not_exist_is_a_400() -> None:
    with pytest.raises(Refused) as caught:
        micros_of("2026-02-30T00:00:00Z")
    assert caught.value.status == 400


def test_an_offset_of_a_day_is_a_400() -> None:
    with pytest.raises(Refused) as caught:
        micros_of("2026-01-01T00:00:00+24:00")
    assert caught.value.status == 400


def test_a_valid_time_is_kept_to_the_microsecond_in_utc() -> None:
    assert micros_of("2026-01-01T01:00:00.5+01:00").microsecond == 500000
    assert micros_of("2026-01-01T01:00:00.5+01:00").hour == 0


@pytest.mark.parametrize("query", ["a=1&a.b=2", "a.b=2&a=1"])
def test_a_name_that_is_a_value_and_a_field_is_a_400(query: str) -> None:
    with pytest.raises(Refused) as caught:
        rest._query(query)
    assert caught.value.status == 400


def test_nested_query_names_still_read() -> None:
    assert rest._query("mask.fieldPaths=a&mask.fieldPaths=b") == {
        "mask": {"fieldPaths": ["a", "b"]}
    }


def test_update_authorized_view_refuses_a_stale_etag(monkeypatch: pytest.MonkeyPatch) -> None:
    view = SimpleNamespace(id=1, etag="new", body={}, deletion_protection=False)

    async def table_row(session: Any, caller: Any, name: str) -> tuple[None, Any]:
        return None, SimpleNamespace()

    async def view_row(session: Any, table: Any, view_id: str) -> Any:
        return view

    async def lock(session: Any, model: Any, row_id: Any) -> None:
        return None

    monkeypatch.setattr(views.cells_db, "table_row", table_row)
    monkeypatch.setattr(views, "_view_row", view_row)
    monkeypatch.setattr(views.n, "lock_row_of", lock)
    request = {
        "authorizedView": {
            "name": "projects/p/instances/i/tables/t/authorizedViews/v",
            "etag": "old",
        }
    }
    with pytest.raises(Refused) as caught:
        asyncio.run(views.update_authorized_view(SimpleNamespace(session=None), None, request))  # type: ignore[arg-type]
    assert caught.value.status == 409
    assert view.etag == "new"


def test_a_google_key_takes_its_queues_only_from_the_queues_option() -> None:
    session = _Session()
    settings = SimpleNamespace(cloud_public_url="https://cloud.example", cloud_tls_cert=None)
    asyncio.run(keys.make_google(session, settings, "s-", None))  # type: ignore[arg-type]
    (row,) = session.added
    assert row.secret_prefix == "s-"
    assert row.queue_prefix is None
    assert row.settings.get("firestore") is None
    asyncio.run(keys.make_google(session, settings, None, queues="q-", firestore="db-"))  # type: ignore[arg-type]
    queued = session.added[1]
    assert queued.queue_prefix == "q-"
    assert queued.secret_prefix is None
    assert queued.settings["firestore"] == "db-"
    assert "bigtable" not in queued.settings


def test_an_azure_key_takes_its_queues_only_from_the_queues_option() -> None:
    session = _Session()
    settings = SimpleNamespace(
        cloud_secret=SecretStr("x" * 48),
        cloud_public_url="https://cloud.example",
        cloud_tls_cert=None,
    )
    asyncio.run(keys.make_azure(session, settings, "s-", None))  # type: ignore[arg-type]
    assert session.added[0].queue_prefix is None
    assert session.added[0].secret_prefix == "s-"
    asyncio.run(keys.make_azure(session, settings, None, queues="q-"))  # type: ignore[arg-type]
    assert session.added[1].queue_prefix == "q-"
    assert session.added[1].secret_prefix is None


def test_the_data_options_are_refused_for_the_clouds_that_do_not_take_them() -> None:
    assert keys.refused_flags("google", {"queues": "q", "firestore": "f", "bigtable": None}) == []
    assert keys.refused_flags("google", {"dynamodb": "t"}) == ["--dynamodb"]
    assert keys.refused_flags("azure", {"firestore": "f", "tables": "t"}) == ["--firestore"]
    assert keys.refused_flags("oracle", {"nosql": "n"}) == []
    assert keys.refused_flags("amazon", {"cosmos": "c", "dynamodb": "t"}) == ["--cosmos"]


def test_a_caller_may_use_a_table_only_under_its_prefix() -> None:
    inside = Caller("k", None, None, table_prefix="app-")
    assert inside.may_use_table("app-orders")
    assert not inside.may_use_table("other")
    assert not Caller("k", None, None).may_use_table("app-orders")

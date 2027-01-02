"""Fixes of the Google SQL calls, with no database: a value that is not text is refused as a bad
value (not as a server failure), and the instance lookups lock their row until the call ends.
These tests have not been run yet: the run is at the end of the list.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from app.cloud.call import Refused
from app.cloud.sql import google_mem_values as mem
from app.cloud.sql import google_memorystore as memorystore
from app.cloud.sql import google_values as values
from app.cloud.sql.google_sql_common import fetch

PROJECT = "p1"


class Session:
    """A session that finds no row, and keeps each statement it was asked to run."""

    def __init__(self) -> None:
        self.statements: list[Any] = []

    async def scalar(self, statement: Any) -> None:
        self.statements.append(statement)
        return None


def refusal_of(work: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value


def test_a_tier_that_is_not_text_is_refused_as_invalid() -> None:
    caught = refusal_of(lambda: values.parse_settings({"tier": []}, values.DEFAULT_SETTINGS, 100))
    assert caught.code == "INVALID_ARGUMENT"
    assert caught.status == 400


def test_a_database_version_that_is_not_text_is_refused_as_invalid() -> None:
    caught = refusal_of(lambda: values.database_version([]))
    assert caught.code == "INVALID_ARGUMENT"
    assert caught.status == 400


def test_a_served_database_version_is_still_accepted() -> None:
    assert values.database_version("POSTGRES_16") == "POSTGRES_16"


def test_a_database_flag_name_that_is_not_text_is_refused_as_invalid() -> None:
    settings = {"databaseFlags": [{"name": [], "value": "1"}]}
    caught = refusal_of(lambda: values.parse_settings(settings, values.DEFAULT_SETTINGS, 100))
    assert caught.code == "INVALID_ARGUMENT"
    assert caught.status == 400


def test_a_memorystore_engine_or_node_that_is_not_text_is_refused_as_invalid() -> None:
    caught_engine = refusal_of(lambda: mem.engine_of([]))
    caught_node = refusal_of(lambda: mem.node_of({}))
    for caught in (caught_engine, caught_node):
        assert caught.code == "INVALID_ARGUMENT"
        assert caught.status == 400


def test_a_served_memorystore_node_is_still_accepted() -> None:
    assert mem.node_of("SHARED_CORE_NANO") == "SHARED_CORE_NANO"


async def test_the_cloud_sql_instance_lookup_locks_its_row() -> None:
    session = Session()
    with pytest.raises(Refused) as caught:
        await fetch(session, PROJECT, "app-db")  # type: ignore[arg-type]
    assert caught.value.code == "NOT_FOUND"
    text = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert text.endswith("FOR UPDATE")


async def test_the_memorystore_instance_lookup_locks_its_row() -> None:
    session = Session()
    call = SimpleNamespace(session=session)
    with pytest.raises(Refused) as caught:
        await memorystore._fetch(call, PROJECT, "us-central1", "cache-1")  # type: ignore[arg-type]
    assert caught.value.code == "NOT_FOUND"
    text = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert text.endswith("FOR UPDATE")

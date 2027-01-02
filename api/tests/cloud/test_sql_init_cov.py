"""The SQL parts' entry points: a request that is not a SQL call is never answered here, and a
starting Google instance is looked at once, and left starting when it cannot be looked at."""

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from starlette.requests import Request

from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_sql as sql
from app.cloud.sql import serve, settings_google, settle_starting
from app.cloud.sql.tables_google import SqlInstance
from app.config import Settings

from .test_sql_google_handlers import (  # noqa: F401  (the fixtures and the helpers of the handler tests)
    FakeDriver,
    Site,
    act,
    creation,
    driver,
    make_running,
    site,
)


async def test_serve_answers_only_a_sql_call(cloud: FastAPI, cloud_settings: Settings) -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/not-a-sql-call",
        "raw_path": b"/v1/not-a-sql-call",
        "query_string": b"",
        "headers": [],
    }
    http = Request(scope)
    with pytest.raises(ValueError, match="only for SQL calls"):
        await serve(http, "req-1", cloud.state.sessions, cloud_settings)


async def test_a_starting_instance_that_cannot_be_looked_at_is_left_starting(
    site: Site, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_running(site)
    async with site.sessions.begin() as session:
        row = await session.scalar(select(SqlInstance).where(SqlInstance.name == "db-1"))
        assert row is not None
        row.phase = "starting"
    # Containers are off here, so the instance cannot be looked at; the pass goes on without it.
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS", raising=False)
    settings_google.load.cache_clear()
    engine.use(None)
    try:
        await settle_starting(site.sessions, site.settings)
    finally:
        settings_google.load.cache_clear()
    async with site.sessions.begin() as session:
        row = await session.scalar(select(SqlInstance).where(SqlInstance.name == "db-1"))
        assert row is not None
        assert row.phase == "starting"


async def test_a_starting_instance_whose_server_answers_is_running_after_the_pass(
    site: Site, driver: FakeDriver
) -> None:
    await act(site, sql.insert, ("p",), body=creation())
    await settle_starting(site.sessions, site.settings)
    async with site.sessions.begin() as session:
        row = await session.scalar(select(SqlInstance).where(SqlInstance.name == "db-1"))
        assert row is not None
        assert row.phase == "running"

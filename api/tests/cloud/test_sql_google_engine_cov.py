"""The container side of Cloud SQL and Memorystore (google_engine.py), with a fake box that records
each command: a full port range, a create whose volume cannot be made, an instance whose server does
not answer yet, a restore whose dump does not load, the stop, start and removal of containers, and
the statements run on a Postgres instance, with the errors a server gives back. A failed launch
removes every volume it made, even when one removal fails.
"""

from typing import Any, cast

import psycopg
import pytest
from fastapi import FastAPI
from psycopg import sql

from app.cloud.call import Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql import settings_google
from app.cloud.sql.tables_google import SqlInstance
from app.config import Settings

from .test_sql_google_memorystore_http import (  # noqa: F401  (the fixtures and helpers of those tests)
    LOCATION,
    Client,
    FakeDriver,
    create,
    driver,
    http,
    other,
    owner,
    refusal,
)

# The query function before any test replaces it, so the real statements run in the tests below.
real_query = engine.query
VALKEY_SETTINGS: dict[str, Any] = {
    "nodeType": "CUSTOM_MICRO",
    "engineConfigs": {},
    "labels": {},
    "deletionProtectionEnabled": False,
}
POSTGRES_SETTINGS: dict[str, Any] = {"tier": "db-f1-micro", "dataDiskSizeGb": 10}


class Box:
    """A fake container box. Every command answers 0, except psql, which answers `psql_exit`."""

    def __init__(self, psql_exit: int = 0) -> None:
        self.calls: list[str] = []
        self.psql_exit = psql_exit

    async def run(self, spec: Any) -> engine.box.Started:
        self.calls.append(f"run {spec.name}")
        return engine.box.Started(id=f"new-{spec.name}", name=spec.name, network="net", ports={})

    async def stop(self, ref: str) -> None:
        self.calls.append(f"stop {ref}")

    async def start(self, ref: str) -> None:
        self.calls.append(f"start {ref}")

    async def remove(self, ref: str) -> None:
        self.calls.append(f"remove {ref}")

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(f"volume_create {name}")

    async def volume_remove(self, name: str) -> None:
        self.calls.append(f"volume_remove {name}")

    async def execute(
        self, ref: str, argv: list[str], timeout_s: int = 60, *, env: dict[str, str] | None = None
    ) -> engine.box.ExecResult:
        self.calls.append(f"execute {argv[0]}")
        if argv[0] == "psql":
            return engine.box.ExecResult(self.psql_exit, "")
        return engine.box.ExecResult(0, "PONG")


@pytest.fixture
def fake_box() -> Any:
    box = Box()
    engine.use(cast(Any, box))
    yield box
    engine.use(None)


def instance(**changes: Any) -> SqlInstance:
    fields: dict[str, Any] = {
        "id": "a1b2c3d4e5f6a7b8c9d0",
        "service": engine.MEMORYSTORE,
        "project": "p",
        "region": LOCATION,
        "name": "cache-1",
        "engine": "VALKEY",
        "version": "VALKEY_8_0",
        "phase": "running",
        "settings": dict(VALKEY_SETTINGS),
        "secret": None,
        "container_id": "c-1",
        "host_port": 26150,
        "pending": None,
        "error": None,
    }
    return SqlInstance(**(fields | changes))


async def test_a_new_instance_is_refused_when_every_port_of_the_range_is_held(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_SQL_PORTS_FROM", "26100")
    monkeypatch.setenv("GOOGLE_SQL_PORTS_TO", "26100")
    settings_google.load.cache_clear()
    assert (await create(owner, "cache-1")).status_code == 200
    refusal(await create(owner, "cache-2"), 429, "RESOURCE_EXHAUSTED")
    settings_google.load.cache_clear()


async def test_a_create_whose_volume_cannot_be_made_is_refused_and_leaves_no_instance(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_room(name: str, size_mb: int) -> None:
        raise Refused("InvalidParameterValue", "There is no room for another volume.", 400)

    monkeypatch.setattr(driver, "volume_create", no_room)
    response = await create(owner, "cache-1")
    assert response.status_code == 400, response.text
    assert "There is no room" in response.json()["error"]["message"]
    assert any(call.startswith("volume_remove ") for call in driver.calls)
    got = await owner.call("GET", f"/v1/projects/p/locations/{LOCATION}/instances/cache-1")
    assert got.status_code == 404


async def test_an_instance_whose_server_does_not_answer_stays_creating_until_it_does(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering = driver.execute

    async def loading(ref: str, argv: list[str], env: object = None) -> engine.box.ExecResult:
        return engine.box.ExecResult(1, "LOADING the dataset in memory")

    monkeypatch.setattr(driver, "execute", loading)
    assert (await create(owner, "cache-1")).status_code == 200
    path = f"/v1/projects/p/locations/{LOCATION}/instances/cache-1"
    assert (await owner.call("GET", path)).json()["state"] == "CREATING"
    monkeypatch.setattr(driver, "execute", answering)
    assert (await owner.call("GET", path)).json()["state"] == "ACTIVE"


async def test_a_row_with_no_root_password_cannot_be_opened(cloud_settings: Settings) -> None:
    with pytest.raises(Refused) as raised:
        engine.root_of(cloud_settings, instance(secret=None, service=engine.CLOUD_SQL))
    assert raised.value.status == 500
    assert raised.value.code == "INTERNAL"


async def test_a_row_with_no_container_is_not_ready(fake_box: Box) -> None:
    assert await engine.ready(cast(Any, fake_box), instance(container_id=None)) is False
    assert fake_box.calls == []


async def test_a_restore_whose_dump_does_not_load_leaves_the_instance_failed_with_a_sentence(
    cloud: FastAPI, cloud_settings: Settings, fake_box: Box
) -> None:
    fake_box.psql_exit = 3
    row = instance(
        service=engine.CLOUD_SQL,
        phase="restoring",
        settings=dict(POSTGRES_SETTINGS),
        version="POSTGRES_17",
        pending="backups/b1.sql",
        container_id="c-9",
    )
    async with cloud.state.sessions.begin() as session:
        session.add(row)
        await session.flush()
        await engine.settle(session, cloud_settings, row)
        assert row.phase == "failed"
        assert row.error == "The restore did not finish."
        assert row.pending is None


async def test_a_stopped_instance_is_recreated_without_a_start(
    fake_box: Box, cloud_settings: Settings
) -> None:
    row = instance(phase="stopped", container_id="c-1")
    await engine.recreate(cast(Any, fake_box), cloud_settings, row)
    assert fake_box.calls == ["remove c-1"], "the stopped container is removed and not started"
    assert row.container_id is None
    assert row.phase == "stopped"


async def test_a_running_instance_without_a_container_gets_one_and_starts_again(
    fake_box: Box, cloud_settings: Settings
) -> None:
    row = instance(phase="running", container_id=None)
    await engine.recreate(cast(Any, fake_box), cloud_settings, row)
    assert fake_box.calls == ["run sqlg-" + engine.short_of(row)]
    assert row.container_id == f"new-sqlg-{engine.short_of(row)}"
    assert row.phase == "starting"


async def test_removing_an_instance_with_no_container_removes_only_its_volume(
    fake_box: Box,
) -> None:
    row = instance(container_id=None)
    await engine.remove_all(cast(Any, fake_box), row)
    assert fake_box.calls == [f"volume_remove {engine.data_volume(row)}"]


async def test_a_failed_launch_tries_every_volume_even_when_one_removal_fails(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed: list[str] = []

    class Failing(Box):
        async def volume_create(self, name: str, size_mb: int) -> None:
            raise Refused("InvalidParameterValue", "There is no room.", 400)

        async def volume_remove(self, name: str) -> None:
            removed.append(name)
            if name.endswith("-data"):
                raise RuntimeError("the volume is busy")

    row = instance(
        service=engine.CLOUD_SQL,
        version="POSTGRES_17",
        settings=dict(POSTGRES_SETTINGS),
        secret=engine.seal_root(cloud_settings, "root-pass"),
        container_id=None,
    )
    names = [name for name, _, _ in engine.volumes_of(row)]
    engine.use(cast(Any, Failing()))
    try:
        async with cloud.state.sessions.begin() as session:
            with pytest.raises(Refused):
                await engine.launch(session, cloud_settings, row, "creating")
    finally:
        engine.use(None)
    assert removed == names, "the backup volume is tried even though the data volume is busy"


def patch_connect(
    monkeypatch: pytest.MonkeyPatch,
    *,
    connect_error: Exception | None = None,
    execute_error: Exception | None = None,
    cursor: "Cursor | None" = None,
) -> list[dict[str, object]]:
    """Replaces the connection of psycopg; returns the keyword arguments of each connect."""
    seen: list[dict[str, object]] = []

    class Connection:
        async def __aenter__(self) -> "Connection":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def execute(self, statement: object) -> "Cursor":
            if execute_error is not None:
                raise execute_error
            assert cursor is not None
            return cursor

    async def connect(**kwargs: object) -> Connection:
        seen.append(kwargs)
        if connect_error is not None:
            raise connect_error
        return Connection()

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", connect)
    return seen


class Cursor:
    def __init__(self, rows: list[tuple[object, ...]], has_result: bool) -> None:
        self.rows = rows
        self.description = [("rolname",)] if has_result else None

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


async def test_a_statement_returns_its_rows_and_connects_with_the_root_password_and_port(
    cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = patch_connect(monkeypatch, cursor=Cursor([("app_user",)], has_result=True))
    row = instance(
        service=engine.CLOUD_SQL,
        version="POSTGRES_17",
        settings=dict(POSTGRES_SETTINGS),
        secret=engine.seal_root(cloud_settings, "root-pass"),
        host_port=26151,
    )
    rows = await real_query(cloud_settings, row, sql.SQL("SELECT rolname FROM pg_roles"))
    assert rows == [("app_user",)]
    assert seen[0]["port"] == 26151
    assert seen[0]["password"] == "root-pass"
    assert seen[0]["user"] == "postgres"


async def test_a_statement_without_rows_gives_an_empty_list(
    cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_connect(monkeypatch, cursor=Cursor([], has_result=False))
    row = instance(
        service=engine.CLOUD_SQL,
        version="POSTGRES_17",
        settings=dict(POSTGRES_SETTINGS),
        secret=engine.seal_root(cloud_settings, "root-pass"),
    )
    assert await real_query(cloud_settings, row, sql.SQL("CREATE DATABASE x")) == []


async def test_a_statement_on_an_instance_with_no_port_is_refused_before_connecting(
    cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = patch_connect(monkeypatch, cursor=Cursor([], has_result=False))
    row = instance(host_port=None, secret=engine.seal_root(cloud_settings, "root-pass"))
    with pytest.raises(Refused) as raised:
        await real_query(cloud_settings, row, sql.SQL("SELECT 1"))
    assert raised.value.code == "FAILED_PRECONDITION"
    assert raised.value.message == "The instance has no port yet."
    assert seen == []


async def test_an_instance_that_does_not_answer_is_unavailable_and_the_password_is_not_shown(
    cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_connect(monkeypatch, connect_error=psycopg.OperationalError("connection refused"))
    row = instance(secret=engine.seal_root(cloud_settings, "root-pass"))
    with pytest.raises(Refused) as raised:
        await real_query(cloud_settings, row, sql.SQL("SELECT 1"))
    assert raised.value.code == "UNAVAILABLE"
    assert raised.value.status == 503
    assert "root-pass" not in raised.value.message


@pytest.mark.parametrize(
    ("error", "code", "status", "message"),
    [
        (
            psycopg.errors.DuplicateDatabase("taken"),
            "ALREADY_EXISTS",
            409,
            "That name is already in use.",
        ),
        (
            psycopg.errors.InvalidCatalogName("missing"),
            "NOT_FOUND",
            404,
            "That name does not exist.",
        ),
        (
            psycopg.errors.DependentObjectsStillExist("owned"),
            "FAILED_PRECONDITION",
            400,
            "The name still owns objects.",
        ),
        (psycopg.Error("other"), "FAILED_PRECONDITION", 400, "PostgreSQL refused the change."),
    ],
)
async def test_a_statement_the_server_refuses_becomes_a_refusal_in_its_own_words(
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
    status: int,
    message: str,
) -> None:
    patch_connect(monkeypatch, execute_error=error, cursor=None)
    row = instance(secret=engine.seal_root(cloud_settings, "root-pass"))
    with pytest.raises(Refused) as raised:
        await real_query(cloud_settings, row, sql.SQL("DROP DATABASE x"))
    assert raised.value.code == code
    assert raised.value.status == status
    assert raised.value.message == message

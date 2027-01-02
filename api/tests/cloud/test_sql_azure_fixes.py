"""Fixes of the Azure SQL calls, with a fake driver and a fake session (no database, no container):
a restore reads only a source the key may use, a failed start leaves no container or volume behind,
the instance lookup locks its row, a cache made by the Managed Redis create gets its volumes, and a
deeply nested body is a bad body. These tests have not been run yet: the run is at the end of the
list.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_postgres
from app.cloud.sql import azure_redis_enterprise as enterprise
from app.cloud.sql.tables_azure import AzureSqlInstance
from app.config import Settings

NOW = datetime(2026, 1, 1, tzinfo=UTC)

SUB = "00000000-0000-4000-8000-000000000001"
SERVERS = (
    f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.DBforPostgreSQL/flexibleServers"
)


class FakeDriver:
    """Records the volume and container calls by name. `fail_remove` makes each removal fail."""

    def __init__(self, fail_remove: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_remove = fail_remove

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", name))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))
        if self.fail_remove:
            raise Refused("InternalServerError", "The volume could not be removed.", 500)

    async def remove(self, ref: str) -> None:
        self.calls.append(("remove", ref))
        if self.fail_remove:
            raise Refused("InternalServerError", "The container could not be removed.", 500)


class Session:
    """A session that finds `found` (None: nothing), and keeps each statement it runs."""

    def __init__(self, found: object | None = None) -> None:
        self.statements: list[Any] = []
        self.found = found

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        return SimpleNamespace(scalar_one_or_none=lambda: self.found)


def caller_of(sql_prefix: str | None) -> auth.Caller:
    return auth.Caller("key", None, None, sql_prefix=sql_prefix)


def call_of(session: Session, settings: Settings, body: bytes = b"") -> Call:
    request = Request("PUT", "/", "", {}, body, "request-1")
    return Call(request=request, session=cast(AsyncSession, session), settings=settings, now=NOW)


def row_of(**changes: Any) -> AzureSqlInstance:
    base: dict[str, Any] = {
        "id": uuid4(),
        "volume": "azsql-1",
        "container_id": None,
        "memory_mb": 512,
        "properties": {"cpus": 1, "location": "centralindia"},
        "secret": None,
        "state": "Starting",
    }
    return AzureSqlInstance(**(base | changes))


def refusal_of(work: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value


async def refusal_of_async(work: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        await work()
    return caught.value


async def test_a_restore_refuses_a_source_the_key_does_not_own(settings: Settings) -> None:
    session = Session()
    call = call_of(session, settings)
    caller = caller_of("mine-")
    target = arm.Target(SUB, "rg1", arm.POSTGRES, (("flexibleServers", "mine-copy"),), None)
    props = {
        "createMode": "PointInTimeRestore",
        "sourceServerResourceId": f"{SERVERS}/other-db",
        "pointInTimeUTC": "2026-01-01T00:00:00Z",
        "administratorLoginPassword": "Passw0rd-Long",
    }
    caught = await refusal_of_async(
        lambda: azure_postgres.restore(call, caller, target, "mine-copy", {}, props)
    )
    assert caught.code == "AuthorizationFailed"
    assert caught.status == 403
    assert session.statements == []


async def test_a_restore_looks_for_a_source_the_key_owns(settings: Settings) -> None:
    # The name check passes for an owned source, so the lookup runs and finds nothing here.
    session = Session()
    call = call_of(session, settings)
    caller = caller_of("mine-")
    target = arm.Target(SUB, "rg1", arm.POSTGRES, (("flexibleServers", "mine-copy"),), None)
    props = {
        "createMode": "PointInTimeRestore",
        "sourceServerResourceId": f"{SERVERS}/mine-db",
        "pointInTimeUTC": "2026-01-01T00:00:00Z",
        "administratorLoginPassword": "Passw0rd-Long",
    }
    caught = await refusal_of_async(
        lambda: azure_postgres.restore(call, caller, target, "mine-copy", {}, props)
    )
    assert caught.code == "ResourceNotFound"
    assert len(session.statements) == 1


async def test_a_restore_source_must_be_a_postgres_server(settings: Settings) -> None:
    call = call_of(Session(), settings)
    caller = caller_of("mine-")
    target = arm.Target(SUB, "rg1", arm.POSTGRES, (("flexibleServers", "mine-copy"),), None)
    cache = f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.Cache/redis/mine-db"
    props = {"createMode": "PointInTimeRestore", "sourceServerResourceId": cache}
    caught = await refusal_of_async(
        lambda: azure_postgres.restore(call, caller, target, "mine-copy", {}, props)
    )
    assert caught.code == "InvalidParameter"


async def test_a_failed_server_start_removes_its_container_and_volumes(
    monkeypatch: Any, settings: Settings
) -> None:
    driver = FakeDriver()
    row = row_of()

    async def book_row(session: Any, settings: Any, **kwargs: Any) -> AzureSqlInstance:
        return row

    async def no_args(session: Any, row: Any) -> list[str]:
        return []

    async def start_ok(*args: Any, **kwargs: Any) -> None:
        return None

    async def never_ready(*args: Any, **kwargs: Any) -> None:
        raise Refused("NotSupported", "The server did not start in time. Try again later.")

    monkeypatch.setattr(engine, "enabled_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(engine, "driver_of", lambda call: driver)
    monkeypatch.setattr(engine, "book_row", book_row)
    monkeypatch.setattr(engine, "parameter_args", no_args)
    monkeypatch.setattr(engine, "postgres_spec", lambda *a, **k: None)
    monkeypatch.setattr(engine, "launch", start_ok)
    monkeypatch.setattr(engine, "wait_until_ready", never_ready)
    call = call_of(Session(), settings)
    body = {"location": "centralindia", "sku": {"name": "Standard_B1ms", "tier": "Burstable"}}
    props = {
        "version": "16",
        "administratorLogin": "appadmin",
        "administratorLoginPassword": "Passw0rd-Long",
    }
    target = arm.Target(SUB, "rg1", arm.POSTGRES, (("flexibleServers", "app-db"),), None)
    caught = await refusal_of_async(
        lambda: azure_postgres.create(call, caller_of(""), target, "app-db", body, props)
    )
    assert caught.code == "NotSupported"
    assert ("volume_remove", "azsql-1") in driver.calls
    assert ("volume_remove", "azsql-1-bk") in driver.calls


async def test_a_failed_restore_removes_the_new_server_too(
    monkeypatch: Any, settings: Settings
) -> None:
    driver = FakeDriver()
    source = row_of(
        id=uuid4(),
        volume="azsql-src",
        properties={
            "login": "appadmin",
            "version": "16",
            "storage_gb": 32,
            "retention_days": 7,
            "public_access": "Enabled",
            "sku": "Standard_B1ms",
            "tier": "Burstable",
        },
    )
    new = row_of(volume="azsql-new")

    async def find_source(session: Any, *args: Any) -> AzureSqlInstance:
        return source

    async def book_row(session: Any, settings: Any, **kwargs: Any) -> AzureSqlInstance:
        return new

    async def no_args(session: Any, row: Any) -> list[str]:
        return []

    async def start_ok(*args: Any, **kwargs: Any) -> None:
        return None

    async def fails(*args: Any, **kwargs: Any) -> None:
        raise Refused("InternalServerError", "The command in the server failed.", 500)

    monkeypatch.setattr(engine, "enabled_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(engine, "driver_of", lambda call: driver)
    monkeypatch.setattr(engine, "find_row", find_source)
    monkeypatch.setattr(engine, "book_row", book_row)
    monkeypatch.setattr(engine, "parameter_args", no_args)
    monkeypatch.setattr(engine, "postgres_spec", lambda *a, **k: None)
    monkeypatch.setattr(engine, "launch", start_ok)
    monkeypatch.setattr(engine, "wait_until_ready", start_ok)
    monkeypatch.setattr(engine, "run_in", fails)
    session = Session(found=SimpleNamespace(file="b.dump"))
    call = call_of(session, settings)
    target = arm.Target(SUB, "rg1", arm.POSTGRES, (("flexibleServers", "app-copy"),), None)
    props = {
        "createMode": "PointInTimeRestore",
        "sourceServerResourceId": f"{SERVERS}/app-db",
        "pointInTimeUTC": "2026-01-01T00:00:00Z",
        "administratorLoginPassword": "Passw0rd-Long",
    }
    caught = await refusal_of_async(
        lambda: azure_postgres.restore(
            call, caller_of("app-"), target, "app-copy", {"location": "x"}, props
        )
    )
    assert caught.code == "InternalServerError"
    assert ("volume_remove", "azsql-new") in driver.calls
    assert ("volume_remove", "azsql-new-bk") in driver.calls


async def test_a_failed_discard_step_does_not_keep_the_others() -> None:
    driver = FakeDriver(fail_remove=True)
    row = row_of(container_id="cid-9")
    await engine.discard(driver, row)
    assert ("remove", "cid-9") in driver.calls
    assert ("volume_remove", "azsql-1") in driver.calls
    assert ("volume_remove", "azsql-1-bk") in driver.calls


async def test_the_managed_redis_create_makes_its_volumes_and_removes_them_on_failure(
    monkeypatch: Any, settings: Settings
) -> None:
    driver = FakeDriver()
    row = row_of(memory_mb=512, properties={})

    async def book_row(session: Any, settings: Any, **kwargs: Any) -> AzureSqlInstance:
        return row

    async def never_starts(*args: Any, **kwargs: Any) -> None:
        raise Refused("NotSupported", "The server did not start in time. Try again later.")

    monkeypatch.setattr(
        engine, "enabled_settings", lambda: SimpleNamespace(sql_azure_export_max_mb=256)
    )
    monkeypatch.setattr(engine, "driver_of", lambda call: driver)
    monkeypatch.setattr(engine, "book_row", book_row)
    monkeypatch.setattr(engine, "new_keys", lambda: {"primaryKey": "p", "secondaryKey": "s"})
    monkeypatch.setattr(engine, "seal", lambda settings, keys: b"sealed")
    monkeypatch.setattr(engine, "remake_valkey", never_starts)
    call = call_of(Session(), settings)
    target = arm.Target(SUB, "rg1", arm.CACHE, (("redisEnterprise", "cl1"),), None)
    body = {"location": "centralindia", "sku": {"name": "Balanced_B0"}}
    caught = await refusal_of_async(
        lambda: enterprise.create(call, target, body, {"minimumTlsVersion": "1.2"})
    )
    assert caught.code == "NotSupported"
    assert ("volume_create", "azsql-1") in driver.calls
    assert ("volume_create", "azsql-1-bk") in driver.calls
    assert ("volume_remove", "azsql-1") in driver.calls
    assert ("volume_remove", "azsql-1-bk") in driver.calls


async def test_the_instance_lookup_locks_its_row() -> None:
    session = Session()
    found = await engine.find_row(cast(AsyncSession, session), "postgres", SUB, "rg1", "app-db")
    assert found is None
    text = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert text.endswith("FOR UPDATE")


def test_a_deeply_nested_body_is_a_bad_request(settings: Settings) -> None:
    call = call_of(Session(), settings, body=b"[" * 100000 + b"]" * 100000)
    caught = refusal_of(lambda: arm.body_of(call))
    assert caught.code == "InvalidRequestContent"
    assert caught.status == 400

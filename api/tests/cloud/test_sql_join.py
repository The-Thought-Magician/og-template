"""Checks made when the four SQL parts were joined: the shared driver's calls, the host port ranges,
the name lengths, the settings names, the table classes and the claims. No container is started.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import app.cloud.sql as sql
from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.containers import (
    ContainerDriver,
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
)
from app.cloud.sql import (
    amazon,
    amazon_engines,
    azure,
    azure_engine,
    box,
    google,
    google_engine,
    oracle,
)
from app.cloud.sql.settings_azure import AzureSqlSettings
from app.cloud.sql.settings_google import GoogleSqlSettings
from app.cloud.sql.settings_oracle import OracleSqlSettings
from app.cloud.sql.settings_sql_amazon import SqlSettings
from app.cloud.sql.tables_azure import AzureSqlInstance
from app.cloud.sql.tables_google import SqlInstance
from app.config import Settings
from app.models import Base

RDS_SCOPE = {
    "authorization": "AWS4-HMAC-SHA256 Credential=AKID/20270101/us-east-1/rds/aws4_request"
}
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class NoSession:
    """A session for a call that never reads the database."""


class FakeDriver:
    """Records the driver calls a box makes. It never starts anything."""

    def __init__(self, running: bool = True) -> None:
        self.settings = SimpleNamespace(cloud_run_containers=running)
        self.calls: list[tuple[object, ...]] = []

    async def execute(
        self,
        ref: str,
        command: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> object:
        self.calls.append(("execute", list(command), dict(env or {})))
        return SimpleNamespace(exit_code=0, output="")

    async def run(self, spec: ContainerSpec) -> object:
        self.calls.append(("run", spec))
        return SimpleNamespace(id="container-1")

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", (name, size_mb)))


def box_over(fake: FakeDriver) -> box.Box:
    """The box over a fake driver: the fake has the driver's calls, and no container runs."""
    return box.Box(cast(ContainerDriver, fake))


async def test_the_box_passes_extra_variables_in_the_request_not_argv() -> None:
    fake = FakeDriver()
    await box_over(fake).execute("c1", ["psql", "-c", "select 1"], env={"PGPASSWORD": "x"})
    assert fake.calls == [("execute", ["psql", "-c", "select 1"], {"PGPASSWORD": "x"})]


async def test_the_box_sends_no_variables_when_none_are_given() -> None:
    fake = FakeDriver()
    await box_over(fake).execute("c1", ["true"])
    assert fake.calls == [("execute", ["true"], {})]


async def test_a_bad_variable_is_refused_with_the_drivers_sentence() -> None:
    class Refusing(FakeDriver):
        async def execute(
            self,
            ref: str,
            command: list[str],
            timeout_s: int = 60,
            *,
            env: dict[str, str] | None = None,
        ) -> object:
            raise ContainerError(
                "A variable name is letters, digits and underscores, not starting with a digit."
            )

    with pytest.raises(Refused, match="variable name"):
        await box_over(Refusing()).execute("c1", ["true"], env={"1BAD": "x"})


async def test_a_driver_refusal_becomes_the_cloud_refusal() -> None:
    class Refusing(FakeDriver):
        async def volume_create(self, name: str, size_mb: int) -> None:
            raise ContainerRefused("Containers are off on this server.")

    with pytest.raises(Refused) as refused:
        await box_over(Refusing()).volume_create("v1", 64)
    assert refused.value.message == "Containers are off on this server."


def test_the_box_refuses_when_containers_are_off() -> None:
    with pytest.raises(Refused) as refused:
        box.open_box(cast(ContainerDriver, FakeDriver(running=False)))
    assert refused.value.code == "NotSupported"


def test_the_spec_uses_the_driver_fields_and_runs_as_the_image_user() -> None:
    spec = box.spec(
        name="azsql-1",
        image="postgres:17",
        memory_mb=512,
        cpus=1,
        ports={5432: 26200},
        mounts={"azsql-1": "/var/lib/postgresql/data"},
    )
    assert isinstance(spec, ContainerSpec)
    assert spec.user == box.DB_USER and spec.user != "root"
    assert spec.ports == {5432: 26200}
    assert spec.mounts == {"azsql-1": "/var/lib/postgresql/data"}
    assert spec.pids == box.PIDS


def test_the_host_port_ranges_sit_in_the_driver_range_and_do_not_overlap() -> None:
    no_file: dict[str, Any] = {"_env_file": None}
    limits = ContainerSettings(**no_file)
    ranges = {
        "amazon": (SqlSettings().cloud_sql_port_from, SqlSettings().cloud_sql_port_to),
        "google": (
            GoogleSqlSettings(**no_file).google_sql_ports_from,
            GoogleSqlSettings(**no_file).google_sql_ports_to,
        ),
        "azure": (
            AzureSqlSettings(**no_file).sql_azure_port_from,
            AzureSqlSettings(**no_file).sql_azure_port_to,
        ),
        "oracle": (
            OracleSqlSettings(**no_file).oracle_sql_port_from,
            OracleSqlSettings(**no_file).oracle_sql_port_to,
        ),
    }
    for low, high in ranges.values():
        assert limits.container_port_min <= low <= high <= limits.container_port_max
    spans = sorted(ranges.values())
    for (_, high), (low, _) in zip(spans, spans[1:], strict=False):
        assert high < low


def test_google_names_fit_the_driver_limit_of_40_characters() -> None:
    row = SqlInstance(
        id=str(uuid4()),
        service="cloud-sql",
        version="POSTGRES_17",
        settings={"dataDiskSizeGb": "10"},
    )
    names = [name for name, _, _ in google_engine.volumes_of(row)] + [google_engine.short_of(row)]
    assert all(len(name) <= 40 for name in names)


def test_azure_names_fit_the_driver_limit_of_40_characters() -> None:
    row = AzureSqlInstance(id=uuid4(), kind="postgres")
    volume = f"azsql-{row.id.hex[: azure_engine.NAME_HEX]}"
    assert len(azure_engine.container_name(row)) <= 40
    assert len(volume) <= 40
    assert len(azure_engine.backup_volume(volume)) <= 40


def test_the_settings_do_not_share_an_environment_name() -> None:
    assert "cloud_sql_max_instances" in SqlSettings.model_fields
    assert "cloud_sql_max_instances" not in GoogleSqlSettings.model_fields
    assert "google_sql_max_instances" in GoogleSqlSettings.model_fields


def test_every_table_class_has_its_own_name() -> None:
    import app.cloud.sql.tables_google  # noqa: F401
    import app.cloud.sql.tables_oracle  # noqa: F401

    names = [mapper.class_.__name__ for mapper in Base.registry.mappers]
    assert len(names) == len(set(names))


def test_the_valkey_start_has_no_wait_loop() -> None:
    assert not hasattr(amazon_engines, "VALKEY_GATE")


def test_each_request_goes_to_exactly_one_part() -> None:
    assert sql._part("/", "", RDS_SCOPE) is amazon
    assert sql._part("/sql/v1beta4/projects/p/instances", "", {}) is google
    assert sql._part("/v1/projects/p/locations/r/instances", "", {}) is google
    assert (
        sql._part(
            "/subscriptions/s/resourceGroups/g/providers/Microsoft.Cache/redis", "api-version=1", {}
        )
        is azure
    )
    assert sql._part("/20220315/redisClusters", "", {}) is oracle
    assert sql._part("/", "", {}) is None
    assert (
        azure.matches("/subscriptions/s/resourceGroups/g/providers/Microsoft.Compute/x", "", {})
        is False
    )


def test_amazon_reads_its_own_settings_through_ask(settings: Settings) -> None:
    from app.cloud.sql.amazon_common import Ask
    from app.cloud.sql.amazon_query import Params
    from app.cloud.sql.settings_sql_amazon import SqlSettings

    request = Request("GET", "/", "", {}, b"", "request-1")
    call = Call(
        request=request, session=cast(AsyncSession, NoSession()), settings=settings, now=NOW
    )
    ask = Ask(call=call, caller=auth.Caller("key", None, None), params=Params(), kind="rds")
    assert isinstance(ask.sql, SqlSettings)


async def test_the_capacity_lock_is_taken_by_key_for_the_transaction() -> None:
    class Session:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, str]]] = []

        async def execute(self, statement: object, params: dict[str, str]) -> None:
            self.calls.append((str(statement), params))

    session = Session()
    await box.capacity_lock(cast(AsyncSession, session), "google")
    assert session.calls == [
        ("select pg_advisory_xact_lock(hashtext(:key))", {"key": "sql:google"})
    ]

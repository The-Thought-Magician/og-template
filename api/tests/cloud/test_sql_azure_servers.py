"""Azure SQL calls over HTTP, with the database and a fake container driver: servers, databases,
parameters, backups, Valkey caches and Managed Redis clusters. No container starts and no cloud is
called. The keys are made in the test, and the tokens are made with the server's own secret.
These tests have not been run yet: the run is at the end of the list.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest

from app import config
from app.cloud import auth, tokens
from app.cloud import keys as cloud_keys
from app.cloud.containers import ContainerDriver
from app.cloud.server import create_app
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import box
from app.models import CloudKey
from tests.reset import empty_tables

SUB = "00000000-0000-4000-8000-000000000002"
RG = f"/subscriptions/{SUB}/resourceGroups/rg1"
PG = f"{RG}/providers/Microsoft.DBforPostgreSQL/flexibleServers"
REDIS = f"{RG}/providers/Microsoft.Cache/redis"
ENTERPRISE = f"{RG}/providers/Microsoft.Cache/redisEnterprise"
PG_VERSION = "api-version=2026-10-01"
CACHE_VERSION = "api-version=2024-11-01"
ENTERPRISE_VERSION = "api-version=2026-09-01"
GOOD_PASSWORD = "Good-pass1"


@dataclass
class Started:
    id: str


@dataclass
class Result:
    exit_code: int
    output: str
    # Helper jobs (run_job) answer with this too; a job is never past its time limit here.
    timed_out: bool = False


@dataclass
class FakeDriver:
    """Records what the server asks of the containers. Nothing runs."""

    runs: list[Any] = field(default_factory=list)
    execs: list[list[str]] = field(default_factory=list)
    # The environment of each command, as the driver got it: where a password must be.
    envs: list[dict[str, str]] = field(default_factory=list)
    volumes: set[str] = field(default_factory=set)
    removed: list[str] = field(default_factory=list)
    # When set, the next command answers with exit code 1, as a failed dump does.
    fail_next: bool = False
    jobs: list[list[str]] = field(default_factory=list)

    async def run(self, spec: Any) -> Started:
        self.runs.append(spec)
        return Started(f"container-{len(self.runs)}")

    async def stop(self, container_id: str) -> None:
        return None

    async def start(self, container_id: str) -> None:
        return None

    async def remove(self, container_id: str) -> None:
        self.removed.append(container_id)

    async def execute(
        self,
        container_id: str,
        argv: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> Result:
        self.execs.append(list(argv))
        self.envs.append(dict(env or {}))
        if self.fail_next:
            self.fail_next = False
            return Result(1, "")
        # valkey-cli SAVE answers OK; every other command prints nothing.
        return Result(0, "OK" if "SAVE" in argv else "")

    async def run_job(self, spec: Any, timeout_s: int = 300) -> Result:
        """A helper container: `stat` prints a size of 10 bytes, and the other commands print
        nothing."""
        self.jobs.append(list(spec.command))
        return Result(0, "10" if "stat" in spec.command else "")

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.volumes.add(name)

    async def volume_remove(self, name: str) -> None:
        self.volumes.discard(name)


@dataclass
class Setup:
    http: httpx.AsyncClient
    token: str
    driver: FakeDriver


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    fake = FakeDriver()
    monkeypatch.setattr(box, "open_box", lambda driver=None: box.Box(cast(ContainerDriver, fake)))
    monkeypatch.setenv("SQL_AZURE_ENABLED", "true")
    return fake


async def make_setup(
    cloud_settings: config.Settings, driver: FakeDriver, prefix: str = ""
) -> Setup:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        lines = await cloud_keys.make_azure(session, cloud_settings, None)
        client = dict(line.split("=", 1) for line in lines.splitlines())["AZURE_CLIENT_ID"]
        row = await session.get(CloudKey, client)
        assert row is not None
        row.sql_prefix = prefix
    claims = {
        "key": client,
        "aud": arm.MANAGEMENT_AUDIENCE,
        "tid": auth.azure_tenant(cloud_settings),
    }
    token = tokens.issue(auth.server_secret(cloud_settings), "azure", claims, datetime.now(UTC))
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")
    return Setup(http, token, driver)


@pytest.fixture
async def azure(
    tables: None, cloud_settings: config.Settings, driver: FakeDriver
) -> AsyncIterator[Setup]:
    setup = await make_setup(cloud_settings, driver)
    yield setup
    await setup.http.aclose()


def auth_header(setup: Setup) -> dict[str, str]:
    return {"authorization": f"Bearer {setup.token}"}


def server_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "location": "westus",
        "sku": {"name": "Standard_B2s", "tier": "Burstable"},
        "properties": {
            "administratorLogin": "app_admin",
            "administratorLoginPassword": GOOD_PASSWORD,
            "version": "17",
            "storage": {"storageSizeGB": 32},
        },
    }
    body["properties"] |= overrides
    return body


async def create_server(setup: Setup, name: str = "app-db") -> httpx.Response:
    return await setup.http.put(
        f"{PG}/{name}?{PG_VERSION}", json=server_body(), headers=auth_header(setup)
    )


async def test_a_postgres_server_is_created_read_listed_and_deleted(azure: Setup) -> None:
    created = await create_server(azure)
    assert created.status_code == 201
    body = created.json()
    assert body["type"] == "Microsoft.DBforPostgreSQL/flexibleServers"
    assert body["properties"]["state"] == "Ready"
    assert isinstance(body["properties"]["port"], int)
    assert "administratorLoginPassword" not in body["properties"]
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.status_code == 200
    listed = await azure.http.get(f"{PG}?{PG_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in listed.json()["value"]] == ["app-db"]
    gone = await azure.http.delete(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert gone.status_code == 200
    missing = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "ResourceNotFound"


async def test_a_weak_password_is_refused_before_any_container_starts(azure: Setup) -> None:
    body = server_body(administratorLoginPassword="weak")
    response = await azure.http.put(
        f"{PG}/app-db?{PG_VERSION}", json=body, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "PasswordNotComplex"
    assert azure.driver.runs == []


async def test_a_call_without_a_token_is_refused(azure: Setup) -> None:
    response = await azure.http.get(f"{PG}?{PG_VERSION}")
    assert response.status_code == 401


async def test_a_call_without_an_api_version_is_refused(azure: Setup) -> None:
    response = await azure.http.get(PG, headers=auth_header(azure))
    assert response.json()["error"]["code"] == "MissingApiVersionParameter"


async def test_a_database_and_a_parameter_are_set_and_the_change_restarts_the_server(
    azure: Setup,
) -> None:
    await create_server(azure)
    database = await azure.http.put(
        f"{PG}/app-db/databases/shop?{PG_VERSION}",
        json={"properties": {}},
        headers=auth_header(azure),
    )
    assert database.status_code == 201
    assert ["createdb", "-U", "app_admin", "-E", "UTF8", "shop"] in azure.driver.execs
    before = len(azure.driver.runs)
    changed = await azure.http.put(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "200"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert changed.json()["properties"]["value"] == "200"
    assert len(azure.driver.runs) == before + 1
    assert (
        "-c" in azure.driver.runs[-1].command
        and "max_connections=200" in azure.driver.runs[-1].command
    )


async def test_a_parameter_off_the_list_is_refused(azure: Setup) -> None:
    await create_server(azure)
    response = await azure.http.put(
        f"{PG}/app-db/configurations/fsync?{PG_VERSION}",
        json={"properties": {"value": "off"}},
        headers=auth_header(azure),
    )
    assert response.status_code == 404


async def test_a_backup_is_taken_by_hand_and_listed(azure: Setup) -> None:
    await create_server(azure)
    taken = await azure.http.put(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert taken.status_code == 201
    # The dump file is named from the backup's id, and it sits in the backup folder.
    assert any(
        argv[0] == "pg_dump"
        and any(word.startswith("/backups/") and word.endswith(".dump") for word in argv)
        for argv in azure.driver.execs
    )
    listed = await azure.http.get(f"{PG}/app-db/backups?{PG_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in listed.json()["value"]] == ["nightly"]


async def test_a_feature_this_server_does_not_have_is_refused(azure: Setup) -> None:
    await create_server(azure)
    response = await azure.http.put(
        f"{PG}/app-db/firewallRules/office?{PG_VERSION}",
        json={"properties": {"startIpAddress": "1.2.3.4", "endIpAddress": "1.2.3.4"}},
        headers=auth_header(azure),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_key_sees_only_its_own_prefix(
    cloud_settings: config.Settings, driver: FakeDriver
) -> None:
    other = await make_setup(cloud_settings, driver, prefix="other-")
    try:
        response = await other.http.put(
            f"{PG}/app-db?{PG_VERSION}", json=server_body(), headers=auth_header(other)
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "AuthorizationFailed"
    finally:
        await other.http.aclose()


async def test_the_part_off_refuses_every_call(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQL_AZURE_ENABLED", "false")
    response = await azure.http.get(f"{PG}?{PG_VERSION}", headers=auth_header(azure))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_cache_needs_tls_off_and_is_kept_with_its_keys(azure: Setup) -> None:
    sku = {"name": "Standard", "family": "C", "capacity": 1}
    refused = await azure.http.put(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"location": "westus", "properties": {"sku": sku}},
        headers=auth_header(azure),
    )
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "NotSupported"
    created = await azure.http.put(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"location": "westus", "properties": {"sku": sku, "enableNonSslPort": True}},
        headers=auth_header(azure),
    )
    assert created.status_code == 201
    keys = await azure.http.post(f"{REDIS}/c1/listKeys?{CACHE_VERSION}", headers=auth_header(azure))
    first = keys.json()["primaryKey"]
    assert first and keys.json()["secondaryKey"]
    regenerated = await azure.http.post(
        f"{REDIS}/c1/regenerateKey?{CACHE_VERSION}",
        json={"keyType": "Primary"},
        headers=auth_header(azure),
    )
    assert regenerated.json()["primaryKey"] != first


async def test_managed_redis_keeps_its_default_database_settings(azure: Setup) -> None:
    created = await azure.http.put(
        f"{ENTERPRISE}/e1?{ENTERPRISE_VERSION}",
        json={"location": "westus", "sku": {"name": "Balanced_B0"}, "properties": {}},
        headers=auth_header(azure),
    )
    assert created.status_code == 201
    changed = await azure.http.put(
        f"{ENTERPRISE}/e1/databases/default?{ENTERPRISE_VERSION}",
        json={"properties": {"evictionPolicy": "VolatileLRU"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert changed.json()["properties"]["evictionPolicy"] == "VolatileLRU"
    other = await azure.http.get(
        f"{ENTERPRISE}/e1/databases/other?{ENTERPRISE_VERSION}", headers=auth_header(azure)
    )
    assert other.status_code == 400 and other.json()["error"]["code"] == "NotSupported"


async def test_managed_redis_refuses_the_enterprise_tiers(azure: Setup) -> None:
    response = await azure.http.put(
        f"{ENTERPRISE}/e2?{ENTERPRISE_VERSION}",
        json={"location": "westus", "sku": {"name": "Enterprise_E10"}, "properties": {}},
        headers=auth_header(azure),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_second_backup_with_the_same_name_is_refused_before_any_dump(azure: Setup) -> None:
    await create_server(azure)
    first = await azure.http.put(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert first.status_code == 201
    dumps = len([argv for argv in azure.driver.execs if argv[0] == "pg_dump"])
    again = await azure.http.put(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert again.status_code == 409
    assert len([argv for argv in azure.driver.execs if argv[0] == "pg_dump"]) == dumps


async def test_a_failed_dump_is_refused_and_its_file_removed(azure: Setup) -> None:
    await create_server(azure)
    azure.driver.fail_next = True
    failed = await azure.http.put(
        f"{PG}/app-db/backups/broken?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert failed.status_code == 500
    assert failed.json()["error"]["code"] == "InternalServerError"
    assert any(argv[0] == "rm" for argv in azure.driver.execs)
    listed = await azure.http.get(f"{PG}/app-db/backups?{PG_VERSION}", headers=auth_header(azure))
    assert listed.json()["value"] == []


async def test_a_backup_is_deleted_with_its_file(azure: Setup) -> None:
    await create_server(azure)
    await azure.http.put(
        f"{PG}/app-db/backups/gone?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    removed = await azure.http.delete(
        f"{PG}/app-db/backups/gone?{PG_VERSION}", headers=auth_header(azure)
    )
    assert removed.status_code == 200
    assert any(
        argv[0] == "rm" and any(word.endswith(".dump") for word in argv)
        for argv in azure.driver.execs
    )
    listed = await azure.http.get(f"{PG}/app-db/backups?{PG_VERSION}", headers=auth_header(azure))
    assert listed.json()["value"] == []


async def test_a_cache_export_is_kept_and_an_import_names_it_by_prefix(azure: Setup) -> None:
    sku = {"name": "Standard", "family": "C", "capacity": 1}
    made = await azure.http.put(
        f"{REDIS}/c2?{CACHE_VERSION}",
        json={"location": "westus", "properties": {"sku": sku, "enableNonSslPort": True}},
        headers=auth_header(azure),
    )
    assert made.status_code == 201
    body = {"format": "RDB", "prefix": "nightly", "container": "backups"}
    exported = await azure.http.post(
        f"{REDIS}/c2/export?{CACHE_VERSION}", json=body, headers=auth_header(azure)
    )
    assert exported.status_code == 202
    copies = [job for job in azure.driver.jobs if job[0] == "cp"]
    assert any(
        job[-2] == "/data/dump.rdb" and job[-1].startswith("/backups/export-") for job in copies
    )
    imported = await azure.http.post(
        f"{REDIS}/c2/import?{CACHE_VERSION}",
        json={"format": "RDB", "files": ["nightly"]},
        headers=auth_header(azure),
    )
    assert imported.status_code == 202
    unknown = await azure.http.post(
        f"{REDIS}/c2/import?{CACHE_VERSION}",
        json={"format": "RDB", "files": ["other"]},
        headers=auth_header(azure),
    )
    assert unknown.status_code == 400 and unknown.json()["error"]["code"] == "InvalidParameter"
    bad_prefix = await azure.http.post(
        f"{REDIS}/c2/export?{CACHE_VERSION}",
        json={**body, "prefix": "../x"},
        headers=auth_header(azure),
    )
    assert bad_prefix.status_code == 400
    other_format = await azure.http.post(
        f"{REDIS}/c2/export?{CACHE_VERSION}",
        json={**body, "format": "JSON"},
        headers=auth_header(azure),
    )
    assert other_format.status_code == 400

"""The Azure Database for PostgreSQL server calls through the server's door: the address checks, the
name check, the create refusals, the updates, the verbs, and the point-in-time restore.
"""

from datetime import UTC, datetime, timedelta

import pytest

from .test_sql_azure_engine_cov import fail_command
from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    GOOD_PASSWORD,
    PG,
    PG_VERSION,
    REDIS,
    RG,
    SUB,
    Setup,
    auth_header,
    azure,
    create_server,
    driver,
    server_body,
)

ROOT = f"/subscriptions/{SUB}/providers/Microsoft.DBforPostgreSQL"
NEW_PASSWORD = "Fresh-pass2"


@pytest.fixture(autouse=True)
def roomy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A restore needs the memory of two servers, so the total is raised for this file."""
    monkeypatch.setenv("SQL_AZURE_TOTAL_MEMORY_MB", "100000")


async def test_the_name_check_tells_a_free_a_taken_and_an_invalid_name(azure: Setup) -> None:
    body = {"name": "app-db"}
    free = await azure.http.post(
        f"{ROOT}/checkNameAvailability?{PG_VERSION}", json=body, headers=auth_header(azure)
    )
    assert free.json() == {"nameAvailable": True}
    await create_server(azure, "app-db")
    taken = await azure.http.post(
        f"{ROOT}/checkNameAvailability?{PG_VERSION}", json=body, headers=auth_header(azure)
    )
    assert taken.json()["nameAvailable"] is False
    assert taken.json()["reason"] == "AlreadyExists"
    at_location = await azure.http.post(
        f"{ROOT}/locations/westus/checkNameAvailability?{PG_VERSION}",
        json=body,
        headers=auth_header(azure),
    )
    assert at_location.json()["reason"] == "AlreadyExists"
    invalid = await azure.http.post(
        f"{ROOT}/checkNameAvailability?{PG_VERSION}",
        json={"name": "App_DB"},
        headers=auth_header(azure),
    )
    assert invalid.json()["reason"] == "Invalid"


async def test_an_unknown_call_at_the_root_or_of_another_type_is_refused(azure: Setup) -> None:
    other = await azure.http.post(f"{ROOT}/other?{PG_VERSION}", json={}, headers=auth_header(azure))
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "NotSupported"
    wrong_type = await azure.http.get(
        f"{ROOT}/otherThing/x?{PG_VERSION}", headers=auth_header(azure)
    )
    assert wrong_type.status_code == 400
    assert wrong_type.json()["error"]["code"] == "NotSupported"


async def test_a_server_call_without_a_resource_group_is_refused(azure: Setup) -> None:
    response = await azure.http.get(
        f"{ROOT}/flexibleServers/app-db?{PG_VERSION}", headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert "resource group" in response.json()["error"]["message"]


async def test_a_verb_starts_stops_and_restarts_the_server_and_an_unknown_word_is_refused(
    azure: Setup,
) -> None:
    await create_server(azure)
    stopped = await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    assert stopped.status_code == 200
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.json()["properties"]["state"] == "Stopped"
    runs = len(azure.driver.runs)
    restarted = await azure.http.post(
        f"{PG}/app-db/restart?{PG_VERSION}", headers=auth_header(azure)
    )
    assert restarted.status_code == 200
    assert len(azure.driver.runs) == runs + 1
    pause = await azure.http.post(f"{PG}/app-db/pause?{PG_VERSION}", headers=auth_header(azure))
    assert pause.status_code == 400
    assert pause.json()["error"]["code"] == "NotSupported"
    as_get = await azure.http.get(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    assert as_get.status_code == 400


async def test_a_post_on_the_server_itself_is_refused(azure: Setup) -> None:
    await create_server(azure)
    response = await azure.http.post(
        f"{PG}/app-db?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"createMode": "Replica"}, "NotSupported"),
        ({"administratorLogin": 5}, "InvalidParameter"),
        ({"network": {"virtualNetworkSubnet": "/subnets/x"}}, "NotSupported"),
        ({"network": {"publicNetworkAccess": "Maybe"}}, "InvalidParameter"),
        ({"highAvailability": {"mode": "ZoneRedundant"}}, "NotSupported"),
        ({"authConfig": {"activeDirectoryAuth": "Enabled"}}, "NotSupported"),
        ({"dataEncryption": {"type": "AzureKeyVault"}}, "NotSupported"),
        ({"storage": {"storageSizeGB": 31}}, "InvalidParameter"),
        ({"backup": {"backupRetentionDays": 6}}, "InvalidParameter"),
    ],
)
async def test_a_create_with_an_option_this_server_lacks_is_refused(
    azure: Setup, overrides: dict[str, object], code: str
) -> None:
    response = await azure.http.put(
        f"{PG}/app-db?{PG_VERSION}", json=server_body(**overrides), headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert azure.driver.runs == [], "no container starts for a refused create"


async def test_a_create_without_a_location_is_refused(azure: Setup) -> None:
    body = server_body()
    del body["location"]
    response = await azure.http.put(
        f"{PG}/app-db?{PG_VERSION}", json=body, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameter"


async def test_a_create_keeps_its_retention_storage_and_tags_and_a_put_again_updates_it(
    azure: Setup,
) -> None:
    body = server_body(backup={"backupRetentionDays": 14})
    body["tags"] = {"team": "data"}
    created = await azure.http.put(
        f"{PG}/app-db?{PG_VERSION}", json=body, headers=auth_header(azure)
    )
    assert created.status_code == 201
    props = created.json()["properties"]
    assert props["backup"]["backupRetentionDays"] == 14
    assert props["storage"]["storageSizeGB"] == 32
    assert created.json()["tags"] == {"team": "data"}
    again = await azure.http.put(f"{PG}/app-db?{PG_VERSION}", json=body, headers=auth_header(azure))
    assert again.status_code == 200


async def test_a_patch_changes_retention_network_and_tags_but_not_the_version_or_login(
    azure: Setup,
) -> None:
    await create_server(azure)
    changed = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={
            "tags": {"env": "test"},
            "properties": {
                "backup": {"backupRetentionDays": 21},
                "network": {"publicNetworkAccess": "Disabled"},
            },
        },
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    props = changed.json()["properties"]
    assert props["backup"]["backupRetentionDays"] == 21
    assert props["network"]["publicNetworkAccess"] == "Disabled"
    assert changed.json()["tags"] == {"env": "test"}
    for refused in (
        {"version": "16"},
        {"administratorLogin": "other_admin"},
        {"storage": {"storageSizeGB": 64}},
    ):
        response = await azure.http.patch(
            f"{PG}/app-db?{PG_VERSION}",
            json={"properties": refused},
            headers=auth_header(azure),
        )
        assert response.status_code == 400, refused
        assert response.json()["error"]["code"] == "NotSupported", refused


async def test_a_patch_with_a_new_size_restarts_the_server_with_the_new_size(azure: Setup) -> None:
    await create_server(azure)
    runs = len(azure.driver.runs)
    resized = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={"sku": {"name": "Standard_B1ms", "tier": "Burstable"}},
        headers=auth_header(azure),
    )
    assert resized.status_code == 200
    assert resized.json()["sku"]["name"] == "Standard_B1ms"
    assert len(azure.driver.runs) == runs + 1


async def test_a_patch_changes_the_password_in_the_environment_and_never_in_a_command(
    azure: Setup,
) -> None:
    await create_server(azure)
    changed = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={"properties": {"administratorLoginPassword": NEW_PASSWORD}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert {"PW": NEW_PASSWORD, "ROLE": "app_admin", "DB": "postgres"} in azure.driver.envs
    assert not any(NEW_PASSWORD in " ".join(argv) for argv in azure.driver.execs)


@pytest.mark.parametrize("password", [12345678, "weak"])
async def test_a_patch_with_a_bad_password_is_refused(azure: Setup, password: object) -> None:
    await create_server(azure)
    response = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={"properties": {"administratorLoginPassword": password}},
        headers=auth_header(azure),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] in {"InvalidParameter", "PasswordNotComplex"}


async def make_backup(azure: Setup) -> None:
    await create_server(azure, "src-db")
    taken = await azure.http.put(
        f"{PG}/src-db/backups/b1?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert taken.status_code == 201


def restore_body(source: str, when: str, **overrides: object) -> dict[str, object]:
    return server_body(
        createMode="PointInTimeRestore",
        sourceServerResourceId=source,
        pointInTimeUTC=when,
        **overrides,
    )


async def test_a_server_is_restored_from_its_backup_before_the_time_asked(azure: Setup) -> None:
    await make_backup(azure)
    when = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    restored = await azure.http.put(
        f"{PG}/restored?{PG_VERSION}",
        json=restore_body(f"{PG}/src-db", when),
        headers=auth_header(azure),
    )
    assert restored.status_code == 201, restored.json()
    assert restored.json()["properties"]["state"] == "Ready"
    assert restored.json()["properties"]["administratorLogin"] == "app_admin"
    assert "/restore" in azure.driver.runs[-1].mounts.values()
    assert any(
        argv[0] == "pg_restore" and argv[-1].startswith("/restore/") for argv in azure.driver.execs
    )


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("not-an-id", "InvalidParameter"),
        (
            f"/subscriptions/{SUB}/providers/Microsoft.DBforPostgreSQL/flexibleServers/src-db",
            "InvalidParameter",
        ),
        (f"{RG}/providers/Microsoft.DBforPostgreSQL", "InvalidParameter"),
        (f"{REDIS}/src-db", "InvalidParameter"),
    ],
)
async def test_a_restore_needs_the_id_of_a_postgres_server(
    azure: Setup, source: str, code: str
) -> None:
    when = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    response = await azure.http.put(
        f"{PG}/restored?{PG_VERSION}", json=restore_body(source, when), headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


async def test_a_restore_from_a_server_that_is_not_there_is_not_found(azure: Setup) -> None:
    when = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    response = await azure.http.put(
        f"{PG}/restored?{PG_VERSION}",
        json=restore_body(f"{PG}/ghost", when),
        headers=auth_header(azure),
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("when", "overrides", "code"),
    [
        ("2000-01-01T00:00:00+00:00", {}, "NotSupported"),
        ("yesterday", {}, "InvalidParameter"),
        ("2999-01-01T00:00:00", {}, "InvalidParameter"),
        ("2999-01-01T00:00:00+00:00", {"administratorLoginPassword": None}, "InvalidParameter"),
    ],
)
async def test_a_restore_is_refused_for_a_time_with_no_backup_or_a_missing_password(
    azure: Setup, when: str, overrides: dict[str, object], code: str
) -> None:
    await make_backup(azure)
    response = await azure.http.put(
        f"{PG}/restored?{PG_VERSION}",
        json=restore_body(f"{PG}/src-db", when, **overrides),
        headers=auth_header(azure),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


async def test_a_restore_that_fails_leaves_no_server_and_only_the_source_volumes(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_backup(azure)
    fail_command(monkeypatch, azure.driver, "pg_restore")
    when = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    response = await azure.http.put(
        f"{PG}/restored?{PG_VERSION}",
        json=restore_body(f"{PG}/src-db", when),
        headers=auth_header(azure),
    )
    assert response.status_code == 500
    gone = await azure.http.get(f"{PG}/restored?{PG_VERSION}", headers=auth_header(azure))
    assert gone.status_code == 404
    assert len(azure.driver.volumes) == 2, "only the source's two volumes are left"


async def test_the_server_list_of_the_subscription_and_of_a_resource_group_both_show_the_server(
    azure: Setup,
) -> None:
    await create_server(azure)
    across = await azure.http.get(
        f"{ROOT}/flexibleServers?{PG_VERSION}", headers=auth_header(azure)
    )
    assert [item["name"] for item in across.json()["value"]] == ["app-db"]
    in_group = await azure.http.get(f"{PG}?{PG_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in in_group.json()["value"]] == ["app-db"]

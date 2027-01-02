"""The Azure Cache for Redis calls through the server's door: the address checks, the list and the
name check, the create and update refusals, the policy and size changes, the key and reboot calls,
and a cache whose container does not answer. The fake driver is the one of the server tests.
"""

import httpx
import pytest
from sqlalchemy import update

from app import config
from app.cloud.containers.errors import ContainerError
from app.cloud.server import create_app
from app.cloud.sql.tables_azure import AzureSqlInstance

from .test_sql_azure_engine_cov import fail_every_command
from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    CACHE_VERSION,
    REDIS,
    SUB,
    Setup,
    auth_header,
    azure,
    driver,
)

SKU = {"name": "Standard", "family": "C", "capacity": 1}
ROOT = f"/subscriptions/{SUB}/providers/Microsoft.Cache"


def cache_body(**properties: object) -> dict[str, object]:
    return {"location": "westus", "properties": {"sku": SKU, "enableNonSslPort": True} | properties}


async def create_cache(azure: Setup, name: str = "c1", **properties: object) -> httpx.Response:
    return await azure.http.put(
        f"{REDIS}/{name}?{CACHE_VERSION}", json=cache_body(**properties), headers=auth_header(azure)
    )


async def get_cache(azure: Setup, name: str = "c1") -> httpx.Response:
    return await azure.http.get(f"{REDIS}/{name}?{CACHE_VERSION}", headers=auth_header(azure))


async def test_the_cache_list_and_the_name_check_at_the_root_tell_taken_and_invalid_names(
    azure: Setup,
) -> None:
    assert (await create_cache(azure)).status_code == 201
    listed = await azure.http.get(f"{ROOT}/redis?{CACHE_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in listed.json()["value"]] == ["c1"]
    check = f"{ROOT}/checkNameAvailability?{CACHE_VERSION}"
    taken = await azure.http.post(check, json={"name": "c1"}, headers=auth_header(azure))
    assert taken.json() == {"nameAvailable": False}
    free = await azure.http.post(check, json={"name": "c2"}, headers=auth_header(azure))
    assert free.json() == {"nameAvailable": True}
    invalid = await azure.http.post(check, json={"name": "-bad-"}, headers=auth_header(azure))
    assert invalid.json()["reason"] == "Invalid"


async def test_an_unknown_word_at_the_cache_root_is_refused(azure: Setup) -> None:
    response = await azure.http.post(
        f"{ROOT}/other?{CACHE_VERSION}", json={}, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "firewallRules/office"),
        ("POST", "flush"),
        ("POST", "listUpgradeNotifications"),
    ],
)
async def test_a_cache_child_or_action_this_server_lacks_is_refused(
    azure: Setup, method: str, path: str
) -> None:
    response = await azure.http.request(
        method, f"{REDIS}/c1/{path}?{CACHE_VERSION}", headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_cache_call_without_a_resource_group_is_refused(azure: Setup) -> None:
    response = await azure.http.get(f"{ROOT}/redis/c1?{CACHE_VERSION}", headers=auth_header(azure))
    assert response.status_code == 400
    assert "resource group" in response.json()["error"]["message"]


async def test_a_cache_is_read_with_its_port_and_no_tls_port(azure: Setup) -> None:
    await create_cache(azure)
    got = await get_cache(azure)
    assert got.status_code == 200
    props = got.json()["properties"]
    assert isinstance(props["port"], int)
    assert props["sslPort"] is None
    assert props["enableNonSslPort"] is True
    assert props["provisioningState"] == "Succeeded"
    missing = await get_cache(azure, "ghost")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ResourceNotFound"


async def test_a_call_of_the_wrong_method_on_a_cache_or_an_unknown_action_is_refused(
    azure: Setup,
) -> None:
    await create_cache(azure)
    on_cache = await azure.http.post(
        f"{REDIS}/c1?{CACHE_VERSION}", json={}, headers=auth_header(azure)
    )
    assert on_cache.status_code == 400
    as_get = await azure.http.get(
        f"{REDIS}/c1/listKeys?{CACHE_VERSION}", headers=auth_header(azure)
    )
    assert as_get.status_code == 400
    unknown = await azure.http.post(
        f"{REDIS}/c1/nope?{CACHE_VERSION}", json={}, headers=auth_header(azure)
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "NotSupported"


@pytest.mark.parametrize(
    ("properties", "code"),
    [
        ({"zones": ["1"]}, "NotSupported"),
        ({"shardCount": 2}, "NotSupported"),
        ({"subnetId": "/subnets/x"}, "NotSupported"),
        ({"enableNonSslPort": False}, "NotSupported"),
        ({"redisVersion": "5.0"}, "InvalidParameter"),
        ({"redisConfiguration": "not-an-object"}, "InvalidParameter"),
        ({"redisConfiguration": {"maxmemory-delete": "x"}}, "NotSupported"),
        ({"redisConfiguration": {"maxmemory-policy": "noway"}}, "InvalidParameter"),
        ({"sku": {"name": "Basic", "family": "C", "capacity": 9}}, "NotSupported"),
    ],
)
async def test_a_cache_create_with_an_option_this_server_lacks_is_refused(
    azure: Setup, properties: dict[str, object], code: str
) -> None:
    response = await create_cache(azure, "c9", **properties)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert azure.driver.runs == [], "no container starts for a refused create"
    assert azure.driver.volumes == set(), "no volume is left by a refused create"
    assert (await get_cache(azure, "c9")).status_code == 404


async def test_a_cache_create_without_a_location_is_refused(azure: Setup) -> None:
    body = cache_body()
    del body["location"]
    response = await azure.http.put(
        f"{REDIS}/c9?{CACHE_VERSION}", json=body, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameter"


async def test_a_cache_is_changed_in_policy_size_tags_and_tls_and_a_bad_change_is_refused(
    azure: Setup,
) -> None:
    await create_cache(azure)
    runs = len(azure.driver.runs)
    changed = await azure.http.patch(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={
            "tags": {"env": "test"},
            "properties": {
                "redisConfiguration": {"maxmemory-policy": "allkeys-lru"},
                "publicNetworkAccess": "Disabled",
                "minimumTlsVersion": "1.3",
            },
        },
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert len(azure.driver.runs) == runs + 1, "a new policy makes the container again"
    props = changed.json()["properties"]
    assert props["redisConfiguration"]["maxmemory-policy"] == "allkeys-lru"
    assert props["publicNetworkAccess"] == "Disabled"
    assert props["minimumTlsVersion"] == "1.3"
    assert changed.json()["tags"] == {"env": "test"}
    bigger = await azure.http.patch(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"properties": {"sku": {"name": "Standard", "family": "C", "capacity": 2}}},
        headers=auth_header(azure),
    )
    assert bigger.status_code == 200
    assert bigger.json()["properties"]["sku"]["capacity"] == 2
    assert len(azure.driver.runs) == runs + 2, "a new size makes the container again"
    for refused in (
        {"redisVersion": "6.0"},
        {"enableNonSslPort": False},
        {"redisConfiguration": "x"},
        {"redisConfiguration": {"maxmemory-policy": "noway"}},
        {"zones": ["1"]},
    ):
        response = await azure.http.patch(
            f"{REDIS}/c1?{CACHE_VERSION}",
            json={"properties": refused},
            headers=auth_header(azure),
        )
        assert response.status_code == 400, refused


async def test_a_put_on_an_existing_cache_updates_it_and_answers_ok(azure: Setup) -> None:
    assert (await create_cache(azure)).status_code == 201
    again = await create_cache(azure, redisVersion="latest")
    assert again.status_code == 200


async def test_a_cache_is_deleted_with_its_volumes_and_is_then_not_found(azure: Setup) -> None:
    await create_cache(azure)
    assert len(azure.driver.volumes) == 2
    deleted = await azure.http.delete(f"{REDIS}/c1?{CACHE_VERSION}", headers=auth_header(azure))
    assert deleted.status_code == 200
    assert azure.driver.volumes == set()
    assert (await get_cache(azure)).status_code == 404


async def test_a_new_cache_that_does_not_answer_is_refused_and_its_volumes_removed(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_every_command(monkeypatch, azure.driver)
    response = await create_cache(azure)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"
    assert azure.driver.volumes == set()
    assert azure.driver.removed
    assert (await get_cache(azure)).status_code == 404


async def test_a_cache_that_does_not_answer_after_a_change_is_kept_failed(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create_cache(azure)
    fail_every_command(monkeypatch, azure.driver)
    changed = await azure.http.patch(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"properties": {"redisConfiguration": {"maxmemory-policy": "allkeys-lru"}}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert azure.driver.removed, "the container that did not answer is removed"
    assert len(azure.driver.volumes) == 2, "the data and backup volumes are kept"
    got = await get_cache(azure)
    assert got.json()["properties"]["provisioningState"] == "Failed"


async def test_a_cache_reboots_all_nodes_and_another_reboot_is_refused(azure: Setup) -> None:
    await create_cache(azure)
    runs = len(azure.driver.runs)
    rebooted = await azure.http.post(
        f"{REDIS}/c1/forceReboot?{CACHE_VERSION}",
        json={"rebootType": "AllNodes"},
        headers=auth_header(azure),
    )
    assert rebooted.status_code == 200
    assert len(azure.driver.runs) == runs + 1
    other = await azure.http.post(
        f"{REDIS}/c1/forceReboot?{CACHE_VERSION}",
        json={"rebootType": "PrimaryNode"},
        headers=auth_header(azure),
    )
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "NotSupported"


async def test_a_regenerated_secondary_key_changes_alone_and_restarts_nothing(azure: Setup) -> None:
    await create_cache(azure)
    before = (
        await azure.http.post(f"{REDIS}/c1/listKeys?{CACHE_VERSION}", headers=auth_header(azure))
    ).json()
    runs = len(azure.driver.runs)
    regenerated = await azure.http.post(
        f"{REDIS}/c1/regenerateKey?{CACHE_VERSION}",
        json={"keyType": "Secondary"},
        headers=auth_header(azure),
    )
    assert regenerated.status_code == 200
    assert regenerated.json()["primaryKey"] == before["primaryKey"]
    assert regenerated.json()["secondaryKey"] != before["secondaryKey"]
    assert len(azure.driver.runs) == runs
    bad = await azure.http.post(
        f"{REDIS}/c1/regenerateKey?{CACHE_VERSION}",
        json={"keyType": "Tertiary"},
        headers=auth_header(azure),
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "InvalidParameter"


async def test_a_cache_with_no_keys_answers_an_internal_error_not_a_crash(
    azure: Setup, cloud_settings: config.Settings
) -> None:
    await create_cache(azure)
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AzureSqlInstance).where(AzureSqlInstance.name == "c1").values(secret=None)
        )
    response = await azure.http.post(
        f"{REDIS}/c1/listKeys?{CACHE_VERSION}", headers=auth_header(azure)
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "InternalServerError"


async def test_the_caches_of_a_resource_group_are_listed_by_that_group(azure: Setup) -> None:
    await create_cache(azure)
    in_group = await azure.http.get(f"{REDIS}?{CACHE_VERSION}", headers=auth_header(azure))
    assert in_group.status_code == 200
    assert [item["name"] for item in in_group.json()["value"]] == ["c1"]


async def test_a_cache_whose_backup_volume_cannot_be_made_leaves_no_volume(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = azure.driver.volume_create

    async def volume_create(name: str, size_mb: int) -> None:
        if name.endswith("-bk"):
            raise ContainerError("There is no room for another volume.")
        await original(name, size_mb)

    monkeypatch.setattr(azure.driver, "volume_create", volume_create)
    response = await create_cache(azure)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameterValue"
    assert azure.driver.volumes == set(), "the data volume made first is removed again"
    assert (await get_cache(azure)).status_code == 404

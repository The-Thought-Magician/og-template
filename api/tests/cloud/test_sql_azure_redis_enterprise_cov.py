"""Managed Redis clusters (`Microsoft.Cache/redisEnterprise`) over HTTP: the lists, one cluster and
its `default` database, their changes and refusals, and the keys. A change of size or of eviction
makes the container again, as on Azure; a change of tags or network access does not. The fake
driver of the server tests records each container that starts.
"""

import httpx
import pytest
from sqlalchemy import update

from app import config
from app.cloud.server import create_app
from app.models import CloudKey

from .test_sql_azure_engine_cov import fail_every_command
from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    ENTERPRISE,
    ENTERPRISE_VERSION,
    SUB,
    Setup,
    auth_header,
    azure,
    driver,
)


def body(**properties: object) -> dict[str, object]:
    return {"location": "westus", "sku": {"name": "Balanced_B0"}, "properties": properties}


async def put_cluster(azure: Setup, name: str = "e1", **properties: object) -> httpx.Response:
    return await azure.http.put(
        f"{ENTERPRISE}/{name}?{ENTERPRISE_VERSION}",
        json=body(**properties),
        headers=auth_header(azure),
    )


async def send(azure: Setup, method: str, path: str, json: object = None) -> httpx.Response:
    return await azure.http.request(
        method, f"{ENTERPRISE}{path}?{ENTERPRISE_VERSION}", json=json, headers=auth_header(azure)
    )


async def set_key_prefix(cloud_settings: config.Settings, prefix: str) -> None:
    """The one key of the test database gets this SQL name prefix."""
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await session.execute(update(CloudKey).values(sql_prefix=prefix))


async def test_clusters_are_listed_by_group_and_by_subscription_and_a_prefix_key_sees_its_own(
    azure: Setup, cloud_settings: config.Settings
) -> None:
    assert (await put_cluster(azure, "e1")).status_code == 201
    assert (await put_cluster(azure, "app-e2")).status_code == 201
    in_group = await azure.http.get(
        f"{ENTERPRISE}?{ENTERPRISE_VERSION}", headers=auth_header(azure)
    )
    assert sorted(item["name"] for item in in_group.json()["value"]) == ["app-e2", "e1"]
    everywhere = await azure.http.get(
        f"/subscriptions/{SUB}/providers/Microsoft.Cache/redisEnterprise?{ENTERPRISE_VERSION}",
        headers=auth_header(azure),
    )
    assert sorted(item["name"] for item in everywhere.json()["value"]) == ["app-e2", "e1"]
    await set_key_prefix(cloud_settings, "app-")
    own = await azure.http.get(f"{ENTERPRISE}?{ENTERPRISE_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in own.json()["value"]] == ["app-e2"]
    other = await send(azure, "GET", "/e1")
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "AuthorizationFailed"


async def test_a_cluster_is_read_in_azure_shape_and_a_missing_one_is_not_found(
    azure: Setup,
) -> None:
    assert (await put_cluster(azure, "e1")).status_code == 201
    got = await send(azure, "GET", "/e1")
    assert got.status_code == 200
    item = got.json()
    assert item["name"] == "e1"
    assert item["type"] == "Microsoft.Cache/redisEnterprise"
    assert item["location"] == "westus"
    assert item["sku"] == {"name": "Balanced_B0"}
    props = item["properties"]
    assert props["highAvailability"] == "Disabled"
    assert props["minimumTlsVersion"] == "1.2"
    assert props["publicNetworkAccess"] == "Enabled"
    assert props["redisVersion"] == "latest"
    assert props["resourceState"] == "Running"
    missing = await send(azure, "GET", "/ghost")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ResourceNotFound"


async def test_the_default_database_is_listed_and_read_with_its_port_and_policy(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    listed = await send(azure, "GET", "/e1/databases")
    assert [item["name"] for item in listed.json()["value"]] == ["default"]
    got = await send(azure, "GET", "/e1/databases/default")
    assert got.status_code == 200
    assert got.json()["type"] == "Microsoft.Cache/redisEnterprise/databases"
    props = got.json()["properties"]
    assert isinstance(props["port"], int)
    assert props["evictionPolicy"] == "NoEviction"
    assert props["clusteringPolicy"] == "NoCluster"
    assert (await send(azure, "GET", "/ghost/databases")).status_code == 404


async def test_the_eviction_policy_changes_and_only_a_new_policy_makes_the_container_again(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    runs = len(azure.driver.runs)
    same = await send(
        azure, "PUT", "/e1/databases/default", {"properties": {"evictionPolicy": "NoEviction"}}
    )
    assert same.status_code == 200
    assert len(azure.driver.runs) == runs, "the same policy keeps the container"
    changed = await send(
        azure, "PATCH", "/e1/databases/default", {"properties": {"evictionPolicy": "VolatileLFU"}}
    )
    assert changed.status_code == 200
    assert changed.json()["properties"]["evictionPolicy"] == "VolatileLFU"
    assert len(azure.driver.runs) == runs + 1, "a new policy makes the container again"
    bad = await send(
        azure, "PATCH", "/e1/databases/default", {"properties": {"evictionPolicy": "Bogus"}}
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "InvalidParameter"


@pytest.mark.parametrize(
    "properties",
    [
        {"clientProtocol": "Encrypted"},
        {"clusteringPolicy": "EnterpriseCluster"},
        {"accessKeysAuthentication": "AADOnly"},
        {"persistence": {"aofEnabled": True}},
        {"persistence": {"rdbEnabled": True}},
        {"geoReplication": {"group": "g"}},
        {"modules": [{"name": "RediSearch"}]},
        {"notifyKeyspaceEvents": "KEA"},
        {"redisVersion": "6.0"},
    ],
)
async def test_a_database_option_this_server_lacks_is_refused_and_the_container_is_kept(
    azure: Setup, properties: dict[str, object]
) -> None:
    await put_cluster(azure, "e1")
    runs = len(azure.driver.runs)
    response = await send(azure, "PATCH", "/e1/databases/default", {"properties": properties})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"
    assert len(azure.driver.runs) == runs


async def test_a_database_other_than_default_and_a_post_on_a_cluster_are_refused(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    other = await send(azure, "GET", "/e1/databases/other")
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "NotSupported"
    post = await send(azure, "POST", "/e1", {})
    assert post.status_code == 400
    assert post.json()["error"]["code"] == "NotSupported"


async def test_a_new_cluster_that_does_not_answer_is_refused_and_its_volumes_are_removed(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_every_command(monkeypatch, azure.driver)
    response = await put_cluster(azure, "e4")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"
    assert azure.driver.volumes == set()
    assert azure.driver.removed
    assert (await send(azure, "GET", "/e4")).status_code == 404


async def test_the_default_database_cannot_be_removed(azure: Setup) -> None:
    await put_cluster(azure, "e1")
    removed = await send(azure, "DELETE", "/e1/databases/default")
    assert removed.status_code == 400
    assert removed.json()["error"]["code"] == "NotSupported"
    assert (await send(azure, "GET", "/e1/databases/default")).status_code == 200


@pytest.mark.parametrize(
    ("properties", "code"),
    [
        ({"zones": ["1"]}, "NotSupported"),
        ({"identity": {"type": "SystemAssigned"}}, "NotSupported"),
        ({"encryption": {"customerManagedKeyEncryptionEnabled": True}}, "NotSupported"),
        ({"privateEndpointConnections": [{"name": "x"}]}, "NotSupported"),
        ({"redundancyMode": "GeoRedundant"}, "NotSupported"),
        ({"highAvailability": "Enabled"}, "NotSupported"),
        ({"redisVersion": "6.0"}, "InvalidParameter"),
    ],
)
async def test_a_cluster_create_with_an_option_this_server_lacks_is_refused_and_starts_nothing(
    azure: Setup, properties: dict[str, object], code: str
) -> None:
    response = await put_cluster(azure, "e2", **properties)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert azure.driver.runs == [], "no container starts for a refused create"
    assert azure.driver.volumes == set(), "no volume is left by a refused create"
    assert (await send(azure, "GET", "/e2")).status_code == 404


async def test_a_cluster_create_without_a_location_is_refused(azure: Setup) -> None:
    sent = body()
    del sent["location"]
    response = await azure.http.put(
        f"{ENTERPRISE}/e3?{ENTERPRISE_VERSION}", json=sent, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameter"


async def test_a_cluster_is_changed_in_tags_network_access_tls_and_size_and_each_change_is_checked(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    runs = len(azure.driver.runs)
    again = await put_cluster(azure, "e1", minimumTlsVersion="1.3")
    assert again.status_code == 200
    assert again.json()["properties"]["minimumTlsVersion"] == "1.3"
    changed = await send(
        azure,
        "PATCH",
        "/e1",
        {
            "tags": {"env": "test"},
            "properties": {"publicNetworkAccess": "Disabled", "minimumTlsVersion": "1.2"},
        },
    )
    assert changed.status_code == 200
    item = changed.json()
    assert item["tags"] == {"env": "test"}
    assert item["properties"]["publicNetworkAccess"] == "Disabled"
    assert item["properties"]["minimumTlsVersion"] == "1.2"
    assert len(azure.driver.runs) == runs, "tags and network access keep the container"
    bigger = await send(azure, "PATCH", "/e1", {"sku": {"name": "Balanced_B1"}})
    assert bigger.status_code == 200
    assert bigger.json()["sku"]["name"] == "Balanced_B1"
    assert len(azure.driver.runs) == runs + 1, "a new size makes the container again"
    same = await send(azure, "PATCH", "/e1", {"sku": {"name": "Balanced_B1"}})
    assert same.status_code == 200
    assert len(azure.driver.runs) == runs + 1, "the same size keeps the container"
    bad_access = await send(azure, "PATCH", "/e1", {"properties": {"publicNetworkAccess": "Maybe"}})
    assert bad_access.status_code == 400
    assert bad_access.json()["error"]["code"] == "InvalidParameter"
    refused = await send(azure, "PATCH", "/e1", {"properties": {"zones": ["1"]}})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "NotSupported"
    enterprise = await send(azure, "PATCH", "/e1", {"sku": {"name": "Enterprise_E10"}})
    assert enterprise.status_code == 400
    assert enterprise.json()["error"]["code"] == "NotSupported"


async def test_a_cluster_is_deleted_with_its_volumes_and_its_databases_go_with_it(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    assert len(azure.driver.volumes) == 2
    deleted = await send(azure, "DELETE", "/e1")
    assert deleted.status_code == 200
    assert azure.driver.volumes == set()
    assert len(azure.driver.removed) == 1
    assert (await send(azure, "GET", "/e1")).status_code == 404
    assert (await send(azure, "GET", "/e1/databases")).status_code == 404


async def test_the_keys_are_listed_and_a_secondary_regeneration_keeps_the_container(
    azure: Setup,
) -> None:
    await put_cluster(azure, "e1")
    before = (await send(azure, "POST", "/e1/databases/default/listKeys")).json()
    assert before["primaryKey"] and before["secondaryKey"]
    runs = len(azure.driver.runs)
    secondary = await send(
        azure, "POST", "/e1/databases/default/regenerateKey", {"keyType": "Secondary"}
    )
    assert secondary.status_code == 200
    assert secondary.json()["primaryKey"] == before["primaryKey"]
    assert secondary.json()["secondaryKey"] != before["secondaryKey"]
    assert len(azure.driver.runs) == runs
    primary = await send(
        azure, "POST", "/e1/databases/default/regenerateKey", {"keyType": "Primary"}
    )
    assert primary.status_code == 200
    assert primary.json()["primaryKey"] != before["primaryKey"]
    assert len(azure.driver.runs) == runs + 1, "a new primary key makes the container again"
    bad = await send(azure, "POST", "/e1/databases/default/regenerateKey", {"keyType": "Tertiary"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "InvalidParameter"
    missing = await send(azure, "POST", "/ghost/databases/default/listKeys")
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/e1/migrations"),
        ("GET", "/e1/accessPolicyAssignments"),
        ("GET", "/e1/privateLinkResources"),
        ("POST", "/e1/unknownAction"),
        ("POST", "/e1/databases/default/unknownAction"),
    ],
)
async def test_a_child_or_action_of_a_cluster_this_server_lacks_is_refused(
    azure: Setup, method: str, path: str
) -> None:
    await put_cluster(azure, "e1")
    response = await send(azure, method, path, {})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_root_call_other_than_a_list_and_a_call_without_a_group_are_refused(
    azure: Setup,
) -> None:
    root = await azure.http.post(
        f"{ENTERPRISE}?{ENTERPRISE_VERSION}", json={}, headers=auth_header(azure)
    )
    assert root.status_code == 400
    assert root.json()["error"]["code"] == "NotSupported"
    no_group = await azure.http.get(
        f"/subscriptions/{SUB}/providers/Microsoft.Cache/redisEnterprise/e1?{ENTERPRISE_VERSION}",
        headers=auth_header(azure),
    )
    assert no_group.status_code == 400
    assert "resource group" in no_group.json()["error"]["message"]

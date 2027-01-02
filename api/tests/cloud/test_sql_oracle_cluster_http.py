"""OCI Cache clusters over the server: create and update checks, attach and detach of users, lists
and the lifecycle. The fixtures and the fake container driver are the backups file's."""

import httpx
from fastapi import FastAPI

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, COMPARTMENT, USER, Api, FakeDriver
from .test_sql_oracle_backups_http import api, driver, http, sql_on  # noqa: F401  (the fixtures)

CACHE = "/20220315"
CLUSTERS = f"{CACHE}/redisClusters"
USERS = f"{CACHE}/ociCacheUsers"
CONFIGS = f"{CACHE}/ociCacheConfigSets"
OTHER = "ocid1.compartment.oc1..other"
TUNED = {
    "compartmentId": COMPARTMENT,
    "displayName": "tuned",
    "softwareVersion": "VALKEY_8_1",
    "configurationDetails": {"items": [{"configKey": "maxclients", "configValue": "50"}]},
}


async def _cluster(api: Api, body: dict | None = None) -> dict:
    made = await api.send("POST", CLUSTERS, body or CLUSTER)
    assert made.status_code == 202, made.text
    return made.json()


async def _user(api: Api, body: dict | None = None) -> dict:
    made = await api.send("POST", USERS, body or USER)
    assert made.status_code == 200, made.text
    return made.json()


async def _prefixed(cloud: FastAPI, http: httpx.AsyncClient, prefix: str) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=prefix, cloud="oracle", public_key=public, sql_prefix=prefix)
    return Api(http, private, prefix)


async def test_create_refuses_import_and_replicas(api: Api, driver: FakeDriver) -> None:
    for extra in (
        {"importFromObjectStorageDetails": {"bucket": "b"}},
        {"primaryClusterId": "ocid1.rediscluster.oc1..1"},
    ):
        response = await api.send("POST", CLUSTERS, CLUSTER | extra)
        assert response.status_code == 501, extra
        assert response.json()["code"] == "MethodNotImplemented"


async def test_create_needs_memory_and_one_node(api: Api, driver: FakeDriver) -> None:
    missing = await api.send(
        "POST", CLUSTERS, {k: v for k, v in CLUSTER.items() if k != "nodeMemoryInGBs"}
    )
    assert missing.status_code == 400
    assert "nodeMemoryInGBs is required" in missing.json()["message"]
    too_big = await api.send("POST", CLUSTERS, CLUSTER | {"nodeMemoryInGBs": 65})
    assert too_big.status_code == 400
    for extra in ({"nodeCount": 2}, {"shardCount": 2}):
        response = await api.send("POST", CLUSTERS, CLUSTER | extra)
        assert response.status_code == 501, extra


async def test_create_name_outside_the_prefix_is_refused(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    limited = await _prefixed(cloud, http, "zzz-")
    response = await limited.send("POST", CLUSTERS, CLUSTER)
    assert response.status_code == 403
    assert response.json()["code"] == "NotAuthorized"


async def test_create_takes_a_config_set_of_the_same_version(api: Api, driver: FakeDriver) -> None:
    config = (await api.send("POST", CONFIGS, TUNED)).json()
    made = await _cluster(api, CLUSTER | {"ociCacheConfigSetId": config["id"]})
    assert made["ociCacheConfigSetId"] == config["id"]
    assert any("maxclients" in call for call in driver.calls if call[0] == "execute")


async def test_create_refuses_a_config_set_of_another_version(api: Api, driver: FakeDriver) -> None:
    config = (await api.send("POST", CONFIGS, TUNED)).json()
    other = CLUSTER | {"softwareVersion": "VALKEY_7_2", "ociCacheConfigSetId": config["id"]}
    response = await api.send("POST", CLUSTERS, other)
    assert response.status_code == 400
    assert "another engine version" in response.json()["message"]


async def test_create_refuses_a_deleted_or_unknown_config_set(api: Api, driver: FakeDriver) -> None:
    config = (await api.send("POST", CONFIGS, TUNED)).json()
    await api.send("DELETE", f"{CONFIGS}/{config['id']}")
    deleted = await api.send("POST", CLUSTERS, CLUSTER | {"ociCacheConfigSetId": config["id"]})
    assert deleted.status_code == 404
    unknown = await api.send(
        "POST", CLUSTERS, CLUSTER | {"ociCacheConfigSetId": "ocid1.ocicacheconfigset.oc1..ff"}
    )
    assert unknown.status_code == 404


async def test_a_failed_bootstrap_removes_the_new_container(api: Api, driver: FakeDriver) -> None:
    driver.exit_code = 1
    response = await api.send("POST", CLUSTERS, CLUSTER)
    assert response.status_code == 500
    assert response.json()["code"] == "InternalServerError"
    assert any(call[0] == "remove" for call in driver.calls)
    assert any(call[0] == "volume_remove" for call in driver.calls)


async def test_update_refuses_listed_fields_and_other_versions(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    path = f"{CLUSTERS}/{made['id']}"
    for extra in (
        {"clusterMode": "SHARDED"},
        {"backupId": "ocid1.ocicachebackup.oc1..1"},
        {"softwareVersion": "VALKEY_7_2"},
        {"nodeCount": 2},
    ):
        response = await api.send("PUT", path, extra)
        assert response.status_code == 501, extra
    same = await api.send("PUT", path, {"softwareVersion": "VALKEY_8_1"})
    assert same.status_code == 200


async def test_update_tags_security_and_subnet_lists(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    changed = await api.send(
        "PUT",
        f"{CLUSTERS}/{made['id']}",
        {
            "freeformTags": {"team": "ops"},
            "definedTags": {"ns": {"k": "v"}},
            "securityAttributes": {"zone": "a"},
            "nsgIds": ["ocid1.nsg.oc1..1"],
        },
    )
    assert changed.status_code == 200
    assert changed.json()["freeformTags"] == {"team": "ops"}
    assert changed.json()["definedTags"] == {"ns": {"k": "v"}}


async def test_update_name_outside_the_prefix_is_refused(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    limited = await _prefixed(cloud, http, "a-")
    made = await _cluster(limited, CLUSTER | {"displayName": "a-cache"})
    response = await limited.send("PUT", f"{CLUSTERS}/{made['id']}", {"displayName": "b-cache"})
    assert response.status_code == 403


async def test_memory_change_sends_the_acl_again_after_the_restart(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    user = await _user(api)
    await api.send(
        "POST",
        f"{CLUSTERS}/{made['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    before = sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call)
    changed = await api.send("PUT", f"{CLUSTERS}/{made['id']}", {"nodeMemoryInGBs": 2})
    assert changed.status_code == 200
    assert changed.json()["nodeMemoryInGBs"] == 2
    after = sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call)
    assert after > before


async def test_a_memory_change_needs_an_active_or_failed_cluster(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    await api.send("DELETE", f"{CLUSTERS}/{made['id']}")
    response = await api.send("PUT", f"{CLUSTERS}/{made['id']}", {"nodeMemoryInGBs": 2})
    assert response.status_code == 409


async def test_a_failed_memory_change_is_tried_again_by_the_next_change(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    path = f"{CLUSTERS}/{made['id']}"
    driver.refuse = "The memory would pass the total limit."
    failed = await api.send("PUT", path, {"nodeMemoryInGBs": 2})
    assert failed.json()["lifecycleState"] == "FAILED"
    driver.refuse = None
    again = await api.send("PUT", path, {"nodeMemoryInGBs": 2})
    assert again.json()["lifecycleState"] == "ACTIVE"


async def test_a_config_set_change_applies_to_a_running_cluster(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    config = (await api.send("POST", CONFIGS, TUNED)).json()
    changed = await api.send(
        "PUT", f"{CLUSTERS}/{made['id']}", {"ociCacheConfigSetId": config["id"]}
    )
    assert changed.status_code == 200
    assert changed.json()["ociCacheConfigSetId"] == config["id"]
    assert any(env.get("REDISCLI_AUTH") for _, env in driver.execs)
    assert any("maxclients" in command for command, _ in driver.execs)


async def test_a_config_set_change_refuses_another_version_and_a_deleted_set(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    path = f"{CLUSTERS}/{made['id']}"
    other = (await api.send("POST", CONFIGS, TUNED | {"softwareVersion": "VALKEY_9_2"})).json()
    wrong = await api.send("PUT", path, {"ociCacheConfigSetId": other["id"]})
    assert wrong.status_code == 400
    gone = (await api.send("POST", CONFIGS, TUNED | {"displayName": "gone"})).json()
    await api.send("DELETE", f"{CONFIGS}/{gone['id']}")
    deleted = await api.send("PUT", path, {"ociCacheConfigSetId": gone["id"]})
    assert deleted.status_code == 404


async def test_a_config_set_change_needs_an_active_cluster(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    config = (await api.send("POST", CONFIGS, TUNED)).json()
    await api.send("DELETE", f"{CLUSTERS}/{made['id']}")
    response = await api.send(
        "PUT", f"{CLUSTERS}/{made['id']}", {"ociCacheConfigSetId": config["id"]}
    )
    assert response.status_code == 409


async def test_a_second_delete_is_refused_and_the_cluster_is_gone(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    assert (await api.send("DELETE", f"{CLUSTERS}/{made['id']}")).status_code == 202
    again = await api.send("DELETE", f"{CLUSTERS}/{made['id']}")
    assert again.status_code == 409
    got = await api.send("GET", f"{CLUSTERS}/{made['id']}")
    assert got.json()["lifecycleState"] == "DELETED"
    nodes = await api.send("GET", f"{CLUSTERS}/{made['id']}/nodes")
    assert nodes.json() == {"items": []}


async def test_nodes_of_a_running_cluster_is_one_node(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    nodes = await api.send("GET", f"{CLUSTERS}/{made['id']}/nodes")
    assert nodes.json()["items"][0]["privateEndpointIpAddress"] == "127.0.0.1"


async def test_a_cluster_moves_to_another_compartment(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    moved = await api.send(
        "POST", f"{CLUSTERS}/{made['id']}/actions/changeCompartment", {"compartmentId": OTHER}
    )
    assert moved.status_code == 202
    got = await api.send("GET", f"{CLUSTERS}/{made['id']}")
    assert got.json()["compartmentId"] == OTHER


async def test_cluster_lists_filter_and_page(api: Api, driver: FakeDriver) -> None:
    first = await _cluster(api)
    second = await _cluster(api, CLUSTER | {"displayName": "cache-2"})
    by_name = await api.send("GET", CLUSTERS, query="displayName=cache-2")
    assert [item["id"] for item in by_name.json()["items"]] == [second["id"]]
    by_scope = await api.send("GET", CLUSTERS, query=f"compartmentId={COMPARTMENT}")
    assert len(by_scope.json()["items"]) == 2
    by_state = await api.send("GET", CLUSTERS, query="lifecycleState=DELETED")
    assert by_state.json()["items"] == []
    bad = await api.send("GET", CLUSTERS, query="lifecycleState=BOGUS")
    assert bad.status_code == 400
    page = await api.send("GET", CLUSTERS, query="limit=1")
    assert [item["id"] for item in page.json()["items"]] == [first["id"]]
    following = await api.send(
        "GET", CLUSTERS, query=f"limit=1&page={page.headers['opc-next-page']}"
    )
    assert [item["id"] for item in following.json()["items"]] == [second["id"]]


async def test_attach_takes_each_user_once_and_refuses_bad_lists(
    api: Api, driver: FakeDriver
) -> None:
    made = await _cluster(api)
    user = await _user(api)
    path = f"{CLUSTERS}/{made['id']}/actions/attachOciCacheUsers"
    for bad in ([], "one", [1], list(range(21))):
        response = await api.send("POST", path, {"ociCacheUsers": bad})
        assert response.status_code == 400, bad
    assert (await api.send("POST", path, {"ociCacheUsers": [user["id"]]})).status_code == 202
    assert (await api.send("POST", path, {"ociCacheUsers": [user["id"]]})).status_code == 202
    attached = await api.send("POST", f"{CLUSTERS}/{made['id']}/actions/getOciCacheUsers")
    assert attached.json()["items"] == [{"ociCacheUserId": user["id"]}]


async def test_a_deleted_user_cannot_be_attached(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    user = await _user(api)
    await api.send("DELETE", f"{USERS}/{user['id']}")
    response = await api.send(
        "POST",
        f"{CLUSTERS}/{made['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    assert response.status_code == 404


async def test_attach_and_detach_need_an_active_cluster(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    user = await _user(api)
    await api.send("DELETE", f"{CLUSTERS}/{made['id']}")
    body = {"ociCacheUsers": [user["id"]]}
    attach = await api.send("POST", f"{CLUSTERS}/{made['id']}/actions/attachOciCacheUsers", body)
    assert attach.status_code == 409
    detach = await api.send("POST", f"{CLUSTERS}/{made['id']}/actions/detachOciCacheUsers", body)
    assert detach.status_code == 409


async def test_detach_of_a_user_not_attached_changes_nothing(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    user = await _user(api)
    response = await api.send(
        "POST",
        f"{CLUSTERS}/{made['id']}/actions/detachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    assert response.status_code == 202
    attached = await api.send("POST", f"{CLUSTERS}/{made['id']}/actions/getOciCacheUsers")
    assert attached.json()["items"] == []


async def test_a_prefixed_key_does_not_see_a_user_outside_its_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api, driver: FakeDriver
) -> None:
    limited = await _prefixed(cloud, http, "a-")
    made = await _cluster(limited, CLUSTER | {"displayName": "a-cache"})
    user = await _user(api, USER | {"name": "zz_user"})
    await api.send(
        "POST",
        f"{CLUSTERS}/{made['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    seen = await limited.send("POST", f"{CLUSTERS}/{made['id']}/actions/getOciCacheUsers")
    assert seen.json()["items"] == []


async def test_a_cluster_can_be_renamed_within_the_prefix(api: Api, driver: FakeDriver) -> None:
    made = await _cluster(api)
    renamed = await api.send("PUT", f"{CLUSTERS}/{made['id']}", {"displayName": "cache-renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["displayName"] == "cache-renamed"

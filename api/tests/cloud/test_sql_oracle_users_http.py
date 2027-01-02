"""OCI Cache users, config sets and the defaults, over the server. A user's hashes are sent as the
cloud's client sends them. The fixtures and the fake container driver are the backups file's."""

import httpx
from fastapi import FastAPI

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, COMPARTMENT, HASH, USER, Api, FakeDriver
from .test_sql_oracle_backups_http import api, driver, http, sql_on  # noqa: F401  (the fixtures)

CACHE = "/20220315"
CLUSTERS = f"{CACHE}/redisClusters"
USERS = f"{CACHE}/ociCacheUsers"
CONFIGS = f"{CACHE}/ociCacheConfigSets"
DEFAULTS = f"{CACHE}/ociCacheDefaultConfigSets"
TUNED = {
    "compartmentId": COMPARTMENT,
    "displayName": "tuned",
    "softwareVersion": "VALKEY_8_1",
    "configurationDetails": {"items": [{"configKey": "maxclients", "configValue": "50"}]},
}


async def _user(api: Api, body: dict | None = None) -> dict:
    made = await api.send("POST", USERS, body or USER)
    assert made.status_code == 200, made.text
    return made.json()


async def _config(api: Api, body: dict | None = None) -> dict:
    made = await api.send("POST", CONFIGS, body or TUNED)
    assert made.status_code == 200, made.text
    return made.json()


async def _prefixed(cloud: FastAPI, http: httpx.AsyncClient, prefix: str) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=prefix, cloud="oracle", public_key=public, sql_prefix=prefix)
    return Api(http, private, prefix)


def _body(**changes: object) -> dict:
    return USER | changes


async def test_create_user_checks_the_name_and_the_hashes(api: Api, driver: FakeDriver) -> None:
    for name in ("1bad", "default", "has space"):
        response = await api.send("POST", USERS, USER | {"name": name})
        assert response.status_code == 400, name
    no_mode = await api.send(
        "POST", USERS, {k: v for k, v in USER.items() if k != "authenticationMode"}
    )
    assert no_mode.status_code == 400
    iam = await api.send("POST", USERS, _body(authenticationMode={"authenticationType": "IAM"}))
    assert iam.status_code == 501
    bad_hash = _body(
        authenticationMode={"authenticationType": "PASSWORD", "hashedPasswords": ["x"]}
    )
    assert (await api.send("POST", USERS, bad_hash)).status_code == 400
    too_many = _body(
        authenticationMode={"authenticationType": "PASSWORD", "hashedPasswords": [HASH] * 3}
    )
    assert (await api.send("POST", USERS, too_many)).status_code == 400


async def test_create_user_checks_the_acl_and_the_status(api: Api, driver: FakeDriver) -> None:
    bad_acl = await api.send("POST", USERS, _body(aclString="on ~* >secret"))
    assert bad_acl.status_code == 400
    bad_status = await api.send("POST", USERS, _body(status="MAYBE"))
    assert bad_status.status_code == 400
    off = await api.send(
        "POST",
        USERS,
        _body(status="OFF", description="read only", freeformTags={"a": "b"}),
    )
    assert off.status_code == 200
    assert off.json()["status"] == "OFF"
    assert off.json()["description"] == "read only"
    assert off.json()["freeformTags"] == {"a": "b"}


async def test_a_user_name_is_taken_once_per_compartment(api: Api, driver: FakeDriver) -> None:
    await _user(api)
    again = await api.send("POST", USERS, USER)
    assert again.status_code == 409
    assert again.json()["code"] == "Conflict"


async def test_a_user_name_outside_the_prefix_is_refused(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    limited = await _prefixed(cloud, http, "a-")
    response = await limited.send("POST", USERS, USER)
    assert response.status_code == 403


async def test_user_get_and_list_filter_and_page(api: Api, driver: FakeDriver) -> None:
    missing = await api.send("GET", f"{USERS}/ocid1.ocicacheuser.oc1..ff")
    assert missing.status_code == 404
    first = await _user(api)
    second = await _user(api, _body(name="second_user"))
    got = await api.send("GET", f"{USERS}/{first['id']}")
    assert got.json()["name"] == "app_user"
    by_name = await api.send("GET", USERS, query="name=second_user")
    assert [item["id"] for item in by_name.json()["items"]] == [second["id"]]
    by_scope = await api.send("GET", USERS, query=f"compartmentId={COMPARTMENT}")
    assert len(by_scope.json()["items"]) == 2
    deleted = await api.send("GET", USERS, query="lifecycleState=DELETED")
    assert deleted.json()["items"] == []
    bad = await api.send("GET", USERS, query="lifecycleState=BOGUS")
    assert bad.status_code == 400
    page = await api.send("GET", USERS, query="limit=1")
    assert [item["id"] for item in page.json()["items"]] == [first["id"]]
    following = await api.send("GET", USERS, query=f"limit=1&page={page.headers['opc-next-page']}")
    assert [item["id"] for item in following.json()["items"]] == [second["id"]]


async def test_update_user_changes_each_part(api: Api, driver: FakeDriver) -> None:
    user = await _user(api)
    path = f"{USERS}/{user['id']}"
    changed = await api.send(
        "PUT",
        path,
        {
            "description": "ops",
            "aclString": "on ~* +@read",
            "status": "OFF",
            "authenticationMode": {"authenticationType": "PASSWORD", "hashedPasswords": [HASH]},
            "freeformTags": {"team": "ops"},
            "definedTags": {"ns": {"k": "v"}},
        },
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["description"] == "ops"
    assert body["aclString"] == "on ~* +@read"
    assert body["status"] == "OFF"
    assert body["freeformTags"] == {"team": "ops"}
    assert body["definedTags"] == {"ns": {"k": "v"}}
    cleared = await api.send("PUT", path, {"description": None})
    assert cleared.json()["description"] is None


async def test_update_user_refuses_bad_values(api: Api, driver: FakeDriver) -> None:
    user = await _user(api)
    path = f"{USERS}/{user['id']}"
    assert (await api.send("PUT", path, {"aclString": "on ~* >secret"})).status_code == 400
    assert (await api.send("PUT", path, {"status": "MAYBE"})).status_code == 400
    iam = {"authenticationMode": {"authenticationType": "IAM"}}
    assert (await api.send("PUT", path, iam)).status_code == 501


async def test_a_deleted_user_cannot_change(api: Api, driver: FakeDriver) -> None:
    user = await _user(api)
    await api.send("DELETE", f"{USERS}/{user['id']}")
    response = await api.send("PUT", f"{USERS}/{user['id']}", {"description": "late"})
    assert response.status_code == 409


async def test_a_user_change_is_sent_to_a_running_cluster_only(
    api: Api, driver: FakeDriver
) -> None:
    cluster = (await api.send("POST", CLUSTERS, CLUSTER)).json()
    user = await _user(api)
    await api.send(
        "POST",
        f"{CLUSTERS}/{cluster['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    before = sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call)
    await api.send("PUT", f"{USERS}/{user['id']}", {"status": "OFF"})
    after = sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call)
    assert after == before + 1
    await api.send("PUT", f"{CLUSTERS}/{cluster['id']}", {"nodeMemoryInGBs": 2})
    driver.refuse = "The memory would pass the total limit."
    await api.send("PUT", f"{CLUSTERS}/{cluster['id']}", {"nodeMemoryInGBs": 3})
    driver.refuse = None
    frozen = sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call)
    await api.send("PUT", f"{USERS}/{user['id']}", {"status": "ON"})
    assert sum(1 for call in driver.calls if call[0] == "execute" and "SETUSER" in call) == frozen


async def test_delete_user_needs_no_cluster_and_no_second_delete(
    api: Api, driver: FakeDriver
) -> None:
    user = await _user(api)
    cluster = (await api.send("POST", CLUSTERS, CLUSTER)).json()
    attach = f"{CLUSTERS}/{cluster['id']}/actions/attachOciCacheUsers"
    await api.send("POST", attach, {"ociCacheUsers": [user["id"]]})
    blocked = await api.send("DELETE", f"{USERS}/{user['id']}")
    assert blocked.status_code == 409
    assert "Detach" in blocked.json()["message"]
    detach = f"{CLUSTERS}/{cluster['id']}/actions/detachOciCacheUsers"
    await api.send("POST", detach, {"ociCacheUsers": [user["id"]]})
    assert (await api.send("DELETE", f"{USERS}/{user['id']}")).status_code == 202
    again = await api.send("DELETE", f"{USERS}/{user['id']}")
    assert again.status_code == 409
    assert (await api.send("GET", f"{USERS}/{user['id']}")).json()["lifecycleState"] == "DELETED"


async def test_user_moves_and_lists_its_clusters(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api, driver: FakeDriver
) -> None:
    user = await _user(api)
    moved = await api.send(
        "POST", f"{USERS}/{user['id']}/actions/changeCompartment", {"compartmentId": "ocid1.c..x"}
    )
    assert moved.status_code == 202
    cluster = (await api.send("POST", CLUSTERS, CLUSTER)).json()
    await api.send(
        "POST",
        f"{CLUSTERS}/{cluster['id']}/actions/attachOciCacheUsers",
        {"ociCacheUsers": [user["id"]]},
    )
    listed = await api.send("POST", f"{USERS}/{user['id']}/actions/getRedisClusters")
    assert listed.json()["items"] == [{"ociCacheClusterId": cluster["id"]}]
    limited = await _prefixed(cloud, http, "zz-")
    hidden = await limited.send("POST", f"{USERS}/{user['id']}/actions/getRedisClusters")
    assert hidden.status_code == 404


async def test_config_set_create_checks(api: Api, driver: FakeDriver) -> None:
    redis = await api.send("POST", CONFIGS, TUNED | {"softwareVersion": "REDIS_7_0"})
    assert redis.status_code == 501
    unknown = await api.send("POST", CONFIGS, TUNED | {"softwareVersion": "VALKEY_0_0"})
    assert unknown.status_code == 400
    not_a_list = await api.send(
        "POST", CONFIGS, TUNED | {"configurationDetails": {"items": "maxclients"}}
    )
    assert not_a_list.status_code == 400
    too_many = {
        "configurationDetails": {
            "items": [{"configKey": "timeout", "configValue": "1"}] * 4,
        }
    }
    assert (await api.send("POST", CONFIGS, TUNED | too_many)).status_code == 400
    no_key = {"configurationDetails": {"items": [{"configValue": "1"}]}}
    assert (await api.send("POST", CONFIGS, TUNED | no_key)).status_code == 400
    not_a_number = {
        "configurationDetails": {"items": [{"configKey": "timeout", "configValue": "x"}]}
    }
    assert (await api.send("POST", CONFIGS, TUNED | not_a_number)).status_code == 400
    policy = {
        "configurationDetails": {
            "items": [{"configKey": "maxmemory-policy", "configValue": "keep"}]
        }
    }
    assert (await api.send("POST", CONFIGS, TUNED | policy)).status_code == 400
    as_bool = {"configurationDetails": {"items": [{"configKey": "timeout", "configValue": True}]}}
    assert (await api.send("POST", CONFIGS, TUNED | as_bool)).status_code == 400
    in_range = {"configurationDetails": {"items": [{"configKey": "timeout", "configValue": 30}]}}
    made = await api.send("POST", CONFIGS, TUNED | in_range)
    assert made.status_code == 200
    items = made.json()["configurationDetails"]["items"]
    assert {"configKey": "timeout", "configValue": "30"} in items


async def test_config_set_name_is_taken_once_and_kept_under_the_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api, driver: FakeDriver
) -> None:
    await _config(api)
    again = await api.send("POST", CONFIGS, TUNED)
    assert again.status_code == 409
    limited = await _prefixed(cloud, http, "a-")
    outside = await limited.send("POST", CONFIGS, TUNED)
    assert outside.status_code == 403


async def test_config_set_get_list_and_update(api: Api, driver: FakeDriver) -> None:
    missing = await api.send("GET", f"{CONFIGS}/ocid1.ocicacheconfigset.oc1..ff")
    assert missing.status_code == 404
    config = await _config(api)
    assert config["defaultConfigSetId"].endswith("2")
    got = await api.send("GET", f"{CONFIGS}/{config['id']}")
    assert got.json()["displayName"] == "tuned"
    listed = await api.send("GET", CONFIGS, query="displayName=tuned")
    assert [item["id"] for item in listed.json()["items"]] == [config["id"]]
    assert (await api.send("GET", CONFIGS, query="lifecycleState=BOGUS")).status_code == 400
    path = f"{CONFIGS}/{config['id']}"
    same = await api.send("PUT", path, {"displayName": "tuned"})
    assert same.status_code == 200
    renamed = await api.send("PUT", path, {"displayName": "tuned-2", "description": "x"})
    assert renamed.json()["displayName"] == "tuned-2"
    assert renamed.json()["description"] == "x"
    tagged = await api.send("PUT", path, {"freeformTags": {"a": "b"}, "definedTags": {}})
    assert tagged.json()["freeformTags"] == {"a": "b"}
    other = await _config(api, TUNED | {"displayName": "other"})
    clash = await api.send("PUT", path, {"displayName": "other"})
    assert clash.status_code == 409
    assert other["id"] != config["id"]


async def test_a_deleted_config_set_cannot_change_and_is_deleted_once(
    api: Api, driver: FakeDriver
) -> None:
    config = await _config(api)
    path = f"{CONFIGS}/{config['id']}"
    assert (await api.send("DELETE", path)).status_code == 202
    assert (await api.send("DELETE", path)).status_code == 409
    changed = await api.send("PUT", path, {"description": "late"})
    assert changed.status_code == 409


async def test_a_config_set_used_by_a_cluster_is_kept(api: Api, driver: FakeDriver) -> None:
    config = await _config(api)
    cluster = (
        await api.send("POST", CLUSTERS, CLUSTER | {"ociCacheConfigSetId": config["id"]})
    ).json()
    path = f"{CONFIGS}/{config['id']}"
    blocked = await api.send("DELETE", path)
    assert blocked.status_code == 409
    used = await api.send("POST", f"{path}/actions/listAssociatedOciCacheClusters")
    assert used.json()["items"] == [{"id": cluster["id"]}]
    await api.send("DELETE", f"{CLUSTERS}/{cluster['id']}")
    assert (await api.send("DELETE", path)).status_code == 202


async def test_config_set_moves_compartments(api: Api, driver: FakeDriver) -> None:
    config = await _config(api)
    moved = await api.send(
        "POST",
        f"{CONFIGS}/{config['id']}/actions/changeCompartment",
        {"compartmentId": "ocid1.c..y"},
    )
    assert moved.status_code == 202
    got = await api.send("GET", f"{CONFIGS}/{config['id']}")
    assert got.json()["compartmentId"] == "ocid1.c..y"


async def test_config_set_name_outside_the_prefix_is_refused_on_update(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    limited = await _prefixed(cloud, http, "a-")
    config = await _config(limited, TUNED | {"displayName": "a-tuned"})
    renamed = await limited.send("PUT", f"{CONFIGS}/{config['id']}", {"displayName": "zz-tuned"})
    assert renamed.status_code == 403


async def test_defaults_list_and_get_one_each(api: Api, driver: FakeDriver) -> None:
    listed = await api.send("GET", DEFAULTS)
    assert [item["softwareVersion"] for item in listed.json()["items"]] == [
        "VALKEY_7_2",
        "VALKEY_8_1",
        "VALKEY_9_2",
    ]
    one = await api.send("GET", f"{DEFAULTS}/ocid1.ocicachedefaultconfigset.oc1..2")
    assert one.json()["softwareVersion"] == "VALKEY_8_1"
    items = one.json()["defaultConfigurationDetails"]["items"]
    keys = {item["configKey"]: item for item in items}
    assert keys["timeout"]["allowedValues"] == ["0-86400"]
    assert keys["maxmemory-policy"]["dataType"] == "STRING"
    for number in ("0", "4"):
        gone = await api.send("GET", f"{DEFAULTS}/ocid1.ocicachedefaultconfigset.oc1..{number}")
        assert gone.status_code == 404


async def test_config_sets_filter_by_compartment_and_state(api: Api, driver: FakeDriver) -> None:
    config = await _config(api)
    in_scope = await api.send("GET", CONFIGS, query=f"compartmentId={COMPARTMENT}")
    assert [item["id"] for item in in_scope.json()["items"]] == [config["id"]]
    elsewhere = await api.send("GET", CONFIGS, query="compartmentId=ocid1.c..none")
    assert elsewhere.json()["items"] == []
    active = await api.send("GET", CONFIGS, query="lifecycleState=ACTIVE")
    assert len(active.json()["items"]) == 1

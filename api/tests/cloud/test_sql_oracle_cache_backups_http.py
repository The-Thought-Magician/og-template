"""OCI Cache backups and a cluster restored from one, over the server's own routes, with the shared
fake driver. A backup is SAVE in the cluster and a helper container that copies dump.rdb into the
backup volume; a cluster made from a backup gets that file copied in before it starts. Written, not
run.
"""

import httpx
from fastapi import FastAPI

from app.cloud.sql.tables_oracle import OracleSqlInstance

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, COMPARTMENT, Api, FakeDriver
from .test_sql_oracle_backups_http import (  # noqa: F401  (the fixtures)
    _changed,
    _row_id,
    api,
    driver,
    http,
    sql_on,
)

CACHE = "/20220315"
BK = f"{CACHE}/ociCacheBackups"


async def _cluster(api: Api, body: dict | None = None) -> dict:
    made = await api.send("POST", f"{CACHE}/redisClusters", body or CLUSTER)
    assert made.status_code == 202, made.text
    return made.json()


async def _backup(api: Api, cluster_id: str) -> dict:
    made = await api.send("POST", BK, {"sourceClusterId": cluster_id})
    assert made.status_code == 202, made.text
    return made.json()


async def test_a_cache_backup_is_saved_copied_and_listed(api: Api, driver: FakeDriver) -> None:
    cluster = await _cluster(api)
    made = await _backup(api, cluster["id"])
    assert made["lifecycleState"] == "ACTIVE"
    assert made["sourceClusterId"] == cluster["id"]
    assert any(call[0] == "execute" and "SAVE" in call for call in driver.calls)
    copies = [call for call in driver.calls if call[0] == "job" and "cp" in call]
    assert len(copies) == 1 and copies[0][-2] == "/data/dump.rdb"
    assert copies[0][-1].startswith("/backups/snap-")
    listed = await api.send("GET", BK, query=f"sourceClusterId={cluster['id']}")
    assert [item["id"] for item in listed.json()] == [made["id"]]


async def test_a_cluster_from_a_backup_gets_the_file_before_it_starts(
    api: Api, driver: FakeDriver
) -> None:
    cluster = await _cluster(api)
    backup = await _backup(api, cluster["id"])
    other = {**CLUSTER, "displayName": CLUSTER["displayName"] + "-copy", "backupId": backup["id"]}
    restored = await _cluster(api, other)
    assert restored["id"] != cluster["id"]
    copies = [
        call
        for call in driver.calls
        if call[0] == "job" and "cp" in call and call[-1] == "/data/dump.rdb"
    ]
    assert len(copies) == 1
    # The restored cluster is the last one made, so its container is the last run.
    last_run = max(i for i, call in enumerate(driver.calls) if call[0] == "run")
    assert driver.calls.index(copies[0]) < last_run


async def test_a_cache_backup_is_deleted_with_its_file(api: Api, driver: FakeDriver) -> None:
    cluster = await _cluster(api)
    backup = await _backup(api, cluster["id"])
    gone = await api.send("DELETE", f"{BK}/{backup['id']}")
    assert gone.status_code == 202
    removals = [call for call in driver.calls if call[0] == "job" and "rm" in call]
    assert len(removals) == 1 and removals[0][-1].startswith("/backups/snap-")


async def test_a_cache_backup_cannot_be_changed_or_exported(api: Api) -> None:
    cluster = await _cluster(api)
    backup = await _backup(api, cluster["id"])
    changed = await api.send("PUT", f"{BK}/{backup['id']}", {"displayName": "other"})
    assert changed.status_code == 501
    exported = await api.send("POST", f"{BK}/{backup['id']}/actions/exportToObjectStorage", {})
    assert exported.status_code == 501


async def test_a_cache_backup_needs_an_active_cluster_with_a_container(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    cluster = await _cluster(api)
    await api.send("DELETE", f"{CACHE}/redisClusters/{cluster['id']}")
    deleted = await api.send("POST", BK, {"sourceClusterId": cluster["id"]})
    assert deleted.status_code == 409
    other = await _cluster(api)
    await _changed(cloud, _row_id(other["id"]), OracleSqlInstance, container=None)
    no_container = await api.send("POST", BK, {"sourceClusterId": other["id"]})
    assert no_container.status_code == 409
    assert "container" in no_container.json()["message"]


async def test_a_cache_backup_name_must_stay_under_the_key_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, driver: FakeDriver
) -> None:
    private, public = rsa_pair()
    await store_key(cloud, id="pre", cloud="oracle", public_key=public, sql_prefix="a-")
    prefixed = Api(http, private, "pre")
    cluster = await _cluster(prefixed, CLUSTER | {"displayName": "a-cache"})
    refused = await prefixed.send(
        "POST", BK, {"sourceClusterId": cluster["id"], "displayName": "zz"}
    )
    assert refused.status_code == 403


async def test_a_cache_backup_is_read_listed_by_filter_and_deleted_once(
    api: Api, driver: FakeDriver
) -> None:
    cluster = await _cluster(api)
    made = await _backup(api, cluster["id"])
    got = await api.send("GET", f"{BK}/{made['id']}")
    assert got.json()["sourceClusterId"] == cluster["id"]
    everything = await api.send("GET", BK)
    assert [item["id"] for item in everything.json()] == [made["id"]]
    by_scope = await api.send("GET", BK, query=f"compartmentId={COMPARTMENT}")
    assert len(by_scope.json()) == 1
    by_name = await api.send("GET", BK, query=f"displayName={made['displayName']}")
    assert len(by_name.json()) == 1
    by_state = await api.send("GET", BK, query="lifecycleState=DELETED")
    assert by_state.json() == []
    assert (await api.send("DELETE", f"{BK}/{made['id']}")).status_code == 202
    again = await api.send("DELETE", f"{BK}/{made['id']}")
    assert again.status_code == 409


async def test_a_cache_backup_of_a_cluster_with_no_volume_is_gone(
    cloud: FastAPI, api: Api, driver: FakeDriver
) -> None:
    cluster = await _cluster(api)
    made = await _backup(api, cluster["id"])
    await _changed(cloud, _row_id(cluster["id"]), OracleSqlInstance, volume=None)
    response = await api.send("DELETE", f"{BK}/{made['id']}")
    assert response.status_code == 409
    assert "gone" in response.json()["message"]


async def test_a_cluster_cannot_start_from_a_deleted_or_other_version_backup(
    api: Api, driver: FakeDriver
) -> None:
    cluster = await _cluster(api)
    made = await _backup(api, cluster["id"])
    other_version = CLUSTER | {"softwareVersion": "VALKEY_7_2", "backupId": made["id"]}
    wrong = await api.send("POST", f"{CACHE}/redisClusters", other_version)
    assert wrong.status_code == 400
    assert "another engine version" in wrong.json()["message"]
    await api.send("DELETE", f"{BK}/{made['id']}")
    gone = await api.send("POST", f"{CACHE}/redisClusters", CLUSTER | {"backupId": made["id"]})
    assert gone.status_code == 409

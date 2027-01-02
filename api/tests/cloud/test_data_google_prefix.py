"""The name prefix of a Bigtable key, through the HTTP door on Postgres, for the copies of a table:
a
snapshot or a backup is kept for one table, so a key limited to "app-" must not read, list, restore
or
copy a copy of a table whose name lacks the prefix, even when the instance's name has it."""

from datetime import UTC, datetime, timedelta

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/app-instance-1"
CLUSTER = f"{INSTANCE}/clusters/cluster-1"
SECRET = f"{INSTANCE}/tables/t1"
OWN = f"{INSTANCE}/tables/app-t"
BASE = "/v2"


async def make_world(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "app-instance-1",
            "instance": {"displayName": "app-instance-1"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
        "",
    )
    for table in ("t1", "app-t"):
        await google.ok(
            "POST",
            f"{BASE}/{INSTANCE}/tables",
            {
                "tableId": table,
                "table": {"columnFamilies": {"cf": {}}},
            },
        )
    await google.ok(
        "POST",
        f"{BASE}/{SECRET}:snapshot",
        {
            "cluster": CLUSTER,
            "snapshotId": "s-secret",
            "ttl": "3600s",
        },
    )
    await google.ok(
        "POST",
        f"{BASE}/{OWN}:snapshot",
        {
            "cluster": CLUSTER,
            "snapshotId": "s-own",
            "ttl": "3600s",
        },
    )


async def test_a_snapshot_of_another_table_is_denied(
    google: Google, limited_google: Google
) -> None:
    await make_world(google)
    assert (
        await limited_google.refused("GET", f"{BASE}/{CLUSTER}/snapshots/s-secret")
        == "PERMISSION_DENIED"
    )
    own = await limited_google.ok("GET", f"{BASE}/{CLUSTER}/snapshots/s-own")
    assert own["name"] == f"{CLUSTER}/snapshots/s-own"


async def test_the_snapshot_list_shows_only_the_prefix(
    google: Google, limited_google: Google
) -> None:
    await make_world(google)
    listed = await limited_google.ok("GET", f"{BASE}/{CLUSTER}/snapshots")
    assert [s["name"] for s in listed["snapshots"]] == [f"{CLUSTER}/snapshots/s-own"]


async def test_a_table_cannot_be_made_from_a_foreign_snapshot(
    google: Google, limited_google: Google
) -> None:
    await make_world(google)
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables:createFromSnapshot",
        {
            "tableId": "app-copy",
            "sourceSnapshot": f"{CLUSTER}/snapshots/s-secret",
        },
    )
    assert status == "PERMISSION_DENIED"


async def test_a_backup_of_another_table_is_denied(google: Google, limited_google: Google) -> None:
    await make_world(google)
    made = await google.ok(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {
            "sourceTable": SECRET,
            "expireTime": (datetime.now(UTC) + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "backupId=b-secret",
    )
    assert made["done"] is True
    name = f"{CLUSTER}/backups/b-secret"
    assert await limited_google.refused("GET", f"{BASE}/{name}") == "PERMISSION_DENIED"
    listed = await limited_google.ok("GET", f"{BASE}/{CLUSTER}/backups")
    assert listed["backups"] == []
    assert await limited_google.refused("DELETE", f"{BASE}/{name}") == "PERMISSION_DENIED"

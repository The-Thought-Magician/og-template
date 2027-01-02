"""Bigtable's snapshots and backups through the HTTP door, for the refusals the other tests do not
reach: a cluster name that is not a cluster, a snapshot kept in another instance than its table, a
snapshot or a backup name of the wrong shape, a restore into a table ID that is taken, a restore
into another instance than the copy came from, a backup of a table in another instance, and a
backup expiry that is past or more than 90 days away."""

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import (
    BASE,
    CLUSTER,
    INSTANCE,
    TABLE,
    make_world,
    soon,
)

PROJECT = "projects/p"
OTHER_INSTANCE = f"{PROJECT}/instances/instance-3"
OTHER_CLUSTER = f"{OTHER_INSTANCE}/clusters/cluster-3"


async def make_other_instance(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-3",
            "instance": {"displayName": "instance-3"},
            "clusters": {"cluster-3": {"location": "us-central1-a", "serveNodes": 1}},
        },
        "",
    )


async def make_snapshot(google: Google, snapshot_id: str = "s1") -> str:
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:snapshot",
        {"cluster": CLUSTER, "snapshotId": snapshot_id},
    )
    return f"{CLUSTER}/snapshots/{snapshot_id}"


async def make_backup(google: Google, backup_id: str = "b1") -> str:
    await google.ok(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {"sourceTable": TABLE, "expireTime": soon(2)},
        f"backupId={backup_id}",
    )
    return f"{CLUSTER}/backups/{backup_id}"


async def test_a_snapshot_cluster_must_be_a_cluster_name(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:snapshot",
        {"cluster": f"{INSTANCE}/tables/t1", "snapshotId": "s9"},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_snapshot_is_kept_in_a_cluster_of_the_tables_own_instance(google: Google) -> None:
    await make_world(google)
    await make_other_instance(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{TABLE}:snapshot",
        {"cluster": OTHER_CLUSTER, "snapshotId": "s9"},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_snapshot_name_must_be_a_snapshot_name(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables:createFromSnapshot",
        {"tableId": "t9", "sourceSnapshot": "not-a-snapshot"},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_restore_into_a_table_id_that_is_taken_is_refused(google: Google) -> None:
    await make_world(google)
    snapshot = await make_snapshot(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables:createFromSnapshot",
        {"tableId": "t1", "sourceSnapshot": snapshot},
    )
    assert refused == "ALREADY_EXISTS"


async def test_a_snapshot_is_restored_only_into_its_own_instance(google: Google) -> None:
    await make_world(google)
    snapshot = await make_snapshot(google)
    await make_other_instance(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{PROJECT}/instances/instance-3/tables:createFromSnapshot",
        {"tableId": "t9", "sourceSnapshot": snapshot},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_backup_is_kept_in_a_cluster_of_the_tables_own_instance(google: Google) -> None:
    await make_world(google)
    await make_other_instance(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{OTHER_CLUSTER}/backups",
        {"sourceTable": TABLE, "expireTime": soon(2)},
        "backupId=b7",
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_backup_name_must_be_a_backup_name(google: Google) -> None:
    await make_world(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups:copy",
        {"backupId": "b2", "sourceBackup": "not-a-backup", "expireTime": soon(2)},
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_backup_cannot_expire_more_than_90_days_away(google: Google) -> None:
    await make_world(google)
    backup = await make_backup(google)
    too_late = await google.refused(
        "PATCH", f"{BASE}/{backup}", {"expireTime": soon(200)}, "updateMask=expireTime"
    )
    assert too_late == "INVALID_ARGUMENT"
    copy_too_late = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups:copy",
        {"backupId": "b2", "sourceBackup": backup, "expireTime": soon(200)},
    )
    assert copy_too_late == "INVALID_ARGUMENT"


async def test_a_backup_copy_cannot_expire_in_the_past(google: Google) -> None:
    await make_world(google)
    backup = await make_backup(google)
    refused = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups:copy",
        {"backupId": "b3", "sourceBackup": backup, "expireTime": "2000-01-01T00:00:00Z"},
    )
    assert refused == "INVALID_ARGUMENT"

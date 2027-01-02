"""Bigtable's admin and data calls that this second round adds, through the HTTP door on Postgres:
IAM policies, hot tablets, snapshots, backups and restores, schema bundles, authorized views and
their reads, and the calls this server still refuses."""

import base64
from datetime import UTC, datetime, timedelta

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-1"
CLUSTER = f"{INSTANCE}/clusters/cluster-1"
TABLE = f"{INSTANCE}/tables/t1"
BASE = "/v2"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def soon(days: int = 1) -> str:
    """A time a few days ahead, as RFC 3339 text, inside the backup limit."""
    moment = datetime.now(UTC) + timedelta(days=days)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


async def make_table(google: Google, table: str = "t1") -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": table,
            "table": {"columnFamilies": {"cf": {}}},
        },
    )


async def make_instance(google: Google) -> None:
    """An instance with one cluster."""
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-1",
            "instance": {"displayName": "instance-1"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
        "",
    )


async def make_world(google: Google) -> None:
    """An instance with one cluster, a table, and one row of one cell."""
    await make_instance(google)
    await make_table(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [
                {
                    "setCell": {
                        "familyName": "cf",
                        "columnQualifier": b64("q"),
                        "timestampMicros": "1000",
                        "value": b64("v1"),
                    }
                }
            ],
        },
    )


def values_of(rows: list[dict]) -> list[str]:
    """The cell values a ReadRows answer holds, as the base64 text it sent."""
    out = []
    for row in rows:
        for chunk in row.get("chunks", []):
            if "value" in chunk:
                out.append(chunk["value"])
    return out


async def test_instance_table_and_cells_round_trip(google: Google) -> None:
    await make_world(google)
    rows = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {
            "rows": {"rowKeys": [b64("r1")]},
        },
    )
    assert values_of(rows) == [b64("v1")]


async def test_iam_policy_is_set_read_and_checked_for_a_stale_copy(google: Google) -> None:
    await make_world(google)
    empty = await google.ok("POST", f"{BASE}/{INSTANCE}:getIamPolicy", {})
    assert empty["bindings"] == []
    reader = {
        "bindings": [{"role": "roles/bigtable.reader", "members": ["user:reader@example.invalid"]}]
    }
    first = await google.ok("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": reader})
    assert first["etag"]
    writer = {"etag": first["etag"], "bindings": []}
    second = await google.ok("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": writer})
    assert second["etag"] and second["etag"] != first["etag"]
    # Two writers hold the first etag; the one that is late is refused, the one on time is not.
    late = {"etag": first["etag"], "bindings": reader["bindings"]}
    assert (
        await google.refused("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": late})
        == "ABORTED"
    )
    on_time = {"etag": second["etag"], "bindings": reader["bindings"]}
    third = await google.ok("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": on_time})
    assert third["bindings"] == reader["bindings"]
    bad = {"bindings": [{"members": ["user:x@example.invalid"]}]}
    assert (
        await google.refused("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": bad})
        == "INVALID_ARGUMENT"
    )


async def test_table_policy_and_permissions(google: Google) -> None:
    await make_world(google)
    granted = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:testIamPermissions",
        {
            "permissions": ["bigtable.tables.readRows"],
        },
    )
    assert granted["permissions"] == ["bigtable.tables.readRows"]
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}:testIamPermissions", {"permissions": ["nope"]}
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused("POST", f"{BASE}/{PROJECT}/instances/none:getIamPolicy", {})
        == "NOT_FOUND"
    )


async def test_hot_tablets_are_listed_empty_for_a_known_cluster(google: Google) -> None:
    await make_world(google)
    answer = await google.ok("GET", f"{BASE}/{CLUSTER}/hotTablets")
    assert answer["hotTablets"] == []
    missing = f"{INSTANCE}/clusters/c9/hotTablets"
    assert await google.refused("GET", f"{BASE}/{missing}") == "NOT_FOUND"


async def test_snapshot_make_read_copy_and_delete(google: Google) -> None:
    await make_world(google)
    op = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:snapshot",
        {
            "cluster": CLUSTER,
            "snapshotId": "s1",
            "ttl": "3600s",
        },
    )
    assert op["done"] is True
    snap = f"{CLUSTER}/snapshots/s1"
    got = await google.ok("GET", f"{BASE}/{snap}")
    assert got["sourceTable"]["name"] == TABLE
    listed = await google.ok("GET", f"{BASE}/{CLUSTER}/snapshots")
    assert [s["name"] for s in listed["snapshots"]] == [snap]
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}:snapshot", {"cluster": CLUSTER, "snapshotId": "s1"}
        )
        == "ALREADY_EXISTS"
    )
    made = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables:createFromSnapshot",
        {
            "tableId": "t2",
            "sourceSnapshot": snap,
        },
    )
    assert made["done"] is True
    copied = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables/t2:readRows",
        {
            "rows": {"rowKeys": [b64("r1")]},
        },
    )
    assert values_of(copied) == [b64("v1")]
    await google.ok("DELETE", f"{BASE}/{snap}")
    assert await google.refused("GET", f"{BASE}/{snap}") == "NOT_FOUND"


async def test_snapshot_refusals(google: Google) -> None:
    await make_world(google)
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{TABLE}:snapshot",
            {"cluster": f"{INSTANCE}/clusters/none", "snapshotId": "s2"},
        )
        == "NOT_FOUND"
    )
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}:snapshot", {"cluster": CLUSTER, "snapshotId": "bad id!"}
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{TABLE}:snapshot",
            {"cluster": CLUSTER, "snapshotId": "s3", "ttl": "0s"},
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}/tables:createFromSnapshot",
            {"tableId": "t9", "sourceSnapshot": f"{CLUSTER}/snapshots/none"},
        )
        == "NOT_FOUND"
    )


async def test_backup_make_get_list_update_copy_restore_delete(google: Google) -> None:
    await make_world(google)
    made = await google.ok(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {
            "sourceTable": TABLE,
            "expireTime": soon(2),
        },
        "backupId=b1",
    )
    assert made["done"] is True
    backup = f"{CLUSTER}/backups/b1"
    assert (await google.ok("GET", f"{BASE}/{backup}"))["sourceTable"] == TABLE
    listed = await google.ok("GET", f"{BASE}/{CLUSTER}/backups")
    assert [b["name"] for b in listed["backups"]] == [backup]
    await google.ok("PATCH", f"{BASE}/{backup}", {"expireTime": soon(3)}, "updateMask=expireTime")
    copied = await google.ok(
        "POST",
        f"{BASE}/{CLUSTER}/backups:copy",
        {
            "backupId": "b2",
            "sourceBackup": backup,
            "expireTime": soon(4),
        },
    )
    assert copied["done"] is True
    restored = await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances/instance-1/tables:restore",
        {
            "tableId": "t5",
            "backup": backup,
        },
    )
    assert restored["done"] is True
    values = await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables/t5:readRows",
        {
            "rows": {"rowKeys": [b64("r1")]},
        },
    )
    assert values_of(values) == [b64("v1")]
    await google.ok("DELETE", f"{BASE}/{backup}")
    assert await google.refused("GET", f"{BASE}/{backup}") == "NOT_FOUND"


async def test_backup_refusals(google: Google) -> None:
    await make_world(google)
    too_late = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {"sourceTable": TABLE, "expireTime": soon(200)},
        "backupId=b3",
    )
    assert too_late == "INVALID_ARGUMENT"
    past = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {"sourceTable": TABLE, "expireTime": "2000-01-01T00:00:00Z"},
        "backupId=b4",
    )
    assert past == "INVALID_ARGUMENT"
    other = await google.refused(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {"sourceTable": f"{INSTANCE}/tables/none", "expireTime": soon(1)},
        "backupId=b5",
    )
    assert other == "NOT_FOUND"
    await google.ok(
        "POST",
        f"{BASE}/{CLUSTER}/backups",
        {"sourceTable": TABLE, "expireTime": soon(1)},
        "backupId=b6",
    )
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{CLUSTER}/backups",
            {"sourceTable": TABLE, "expireTime": soon(1)},
            "backupId=b6",
        )
        == "ALREADY_EXISTS"
    )
    assert (
        await google.refused(
            "PATCH",
            f"{BASE}/{CLUSTER}/backups/b6",
            {"expireTime": soon(1)},
            "updateMask=sourceTable",
        )
        == "INVALID_ARGUMENT"
    )


async def test_schema_bundles_round_trip(google: Google) -> None:
    await make_world(google)
    bundle = {"protoSchema": {"protoDescriptors": b64("descriptor-bytes")}}
    made = await google.ok("POST", f"{BASE}/{TABLE}/schemaBundles", bundle, "schemaBundleId=sb1")
    assert made["done"] is True
    got = await google.ok("GET", f"{BASE}/{TABLE}/schemaBundles/sb1")
    assert got["protoSchema"]["protoDescriptors"] == b64("descriptor-bytes")
    listed = await google.ok("GET", f"{BASE}/{TABLE}/schemaBundles")
    assert len(listed["schemaBundles"]) == 1
    await google.ok(
        "PATCH",
        f"{BASE}/{TABLE}/schemaBundles/sb1",
        {"protoSchema": {"protoDescriptors": b64("second")}},
        "updateMask=protoSchema",
    )
    again = await google.ok("GET", f"{BASE}/{TABLE}/schemaBundles/sb1")
    assert again["protoSchema"]["protoDescriptors"] == b64("second")
    await google.ok("DELETE", f"{BASE}/{TABLE}/schemaBundles/sb1")
    assert await google.refused("GET", f"{BASE}/{TABLE}/schemaBundles/sb1") == "NOT_FOUND"


async def test_schema_bundle_refusals(google: Google) -> None:
    await make_world(google)
    empty = {"protoSchema": {"protoDescriptors": ""}}
    assert (
        await google.refused("POST", f"{BASE}/{TABLE}/schemaBundles", empty, "schemaBundleId=sb2")
        == "INVALID_ARGUMENT"
    )
    bundle = {"protoSchema": {"protoDescriptors": b64("x")}}
    await google.ok("POST", f"{BASE}/{TABLE}/schemaBundles", bundle, "schemaBundleId=sb3")
    assert (
        await google.refused("POST", f"{BASE}/{TABLE}/schemaBundles", bundle, "schemaBundleId=sb3")
        == "ALREADY_EXISTS"
    )


async def test_authorized_view_shows_only_its_subset(google: Google) -> None:
    await make_world(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("z1"),
            "mutations": [
                {
                    "setCell": {
                        "familyName": "cf",
                        "columnQualifier": b64("q"),
                        "timestampMicros": "1000",
                        "value": b64("hidden"),
                    }
                }
            ],
        },
    )
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [
                {
                    "setCell": {
                        "familyName": "cf",
                        "columnQualifier": b64("other"),
                        "timestampMicros": "1000",
                        "value": b64("not-shown"),
                    }
                }
            ],
        },
    )
    view = {
        "subsetView": {
            "rowPrefixes": [b64("r")],
            "familySubsets": {"cf": {"qualifiers": [b64("q")]}},
        }
    }
    made = await google.ok("POST", f"{BASE}/{TABLE}/authorizedViews", view, "authorizedViewId=av1")
    assert made["done"] is True
    got = await google.ok("GET", f"{BASE}/{TABLE}/authorizedViews/av1")
    assert got["subsetView"]["rowPrefixes"] == [b64("r")]
    listed = await google.ok("GET", f"{BASE}/{TABLE}/authorizedViews")
    assert len(listed["authorizedViews"]) == 1
    rows = await google.ok(
        "POST",
        f"{BASE}/{TABLE}/authorizedViews/av1:readRows",
        {
            "rows": {"rowKeys": [b64("r1"), b64("z1")]},
        },
    )
    assert values_of(rows) == [b64("v1")]
    await google.ok(
        "PATCH",
        f"{BASE}/{TABLE}/authorizedViews/av1",
        {"subsetView": {"rowPrefixes": [b64("z")], "familySubsets": {}}},
        "updateMask=subsetView",
    )
    await google.ok("DELETE", f"{BASE}/{TABLE}/authorizedViews/av1")
    assert await google.refused("GET", f"{BASE}/{TABLE}/authorizedViews/av1") == "NOT_FOUND"


async def test_authorized_view_refusals(google: Google) -> None:
    await make_world(google)
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{TABLE}/authorizedViews",
            {"subsetView": {"familySubsets": {"bad family!": {}}}},
            "authorizedViewId=av2",
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused("POST", f"{BASE}/{TABLE}/authorizedViews", {}, "authorizedViewId=av2")
        == "INVALID_ARGUMENT"
    )
    await google.ok(
        "POST", f"{BASE}/{TABLE}/authorizedViews", {"subsetView": {}}, "authorizedViewId=av3"
    )
    assert (
        await google.refused(
            "POST", f"{BASE}/{TABLE}/authorizedViews", {"subsetView": {}}, "authorizedViewId=av3"
        )
        == "ALREADY_EXISTS"
    )
    await google.ok(
        "POST", f"{BASE}/{TABLE}/authorizedViews", {"subsetView": {}}, "authorizedViewId=av4"
    )
    rows = await google.ok("POST", f"{BASE}/{TABLE}/authorizedViews/av4:readRows", {"rows": {}})
    assert values_of(rows) == []


async def test_materialized_views_are_refused_and_a_bad_logical_view_is_invalid(
    google: Google,
) -> None:
    """Logical views are built (test_data_google_logical.py); a query that is not a SELECT is
    invalid."""
    await make_world(google)
    assert (
        await google.refused(
            "POST", f"{BASE}/{INSTANCE}/logicalViews", {"query": "SELECT 1"}, "logicalViewId=lv"
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}/materializedViews",
            {"query": "SELECT 1"},
            "materializedViewId=mv",
        )
        == "UNIMPLEMENTED"
    )


async def test_refused_data_calls_name_the_reason(google: Google) -> None:
    await make_world(google)
    assert (
        await google.refused("POST", f"{BASE}/{TABLE}:readChangeStream", {})
        == "FAILED_PRECONDITION"
    )
    assert await google.refused("POST", f"{BASE}/{INSTANCE}:prepareQuery", {}) == "INVALID_ARGUMENT"
    assert await google.refused("POST", f"{BASE}/{INSTANCE}:executeQuery", {}) == "INVALID_ARGUMENT"
    assert await google.refused("POST", f"{BASE}/{TABLE}:undelete", {}) == "NOT_FOUND"
    assert await google.refused("GET", f"{BASE}/{INSTANCE}/memoryLayers") == "NOT_FOUND"


async def test_limited_key_cannot_make_an_instance_outside_its_prefix(
    limited_google: Google,
) -> None:
    refusal = await limited_google.refused(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "instance-1",
            "instance": {"displayName": "instance-1"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
    )
    assert refusal == "PERMISSION_DENIED"

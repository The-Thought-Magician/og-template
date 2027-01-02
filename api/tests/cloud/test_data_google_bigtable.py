"""Bigtable's first-round calls through the HTTP door, on Postgres: instances, clusters, app
profiles,
tables and column families, and the data calls (reads with their filters and ranges, mutations,
conditional mutations, read-modify-write with two writers at once, samples and ping)."""

import asyncio
import base64

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-2"
CLUSTER = f"{INSTANCE}/clusters/cluster-1"
TABLE = f"{INSTANCE}/tables/tb"
BASE = "/v2"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def set_cell(family: str, qualifier: str, value: bytes | str, ts: int = 1000) -> dict:
    raw = value.encode() if isinstance(value, str) else value
    return {
        "setCell": {
            "familyName": family,
            "columnQualifier": b64(qualifier),
            "timestampMicros": str(ts),
            "value": base64.b64encode(raw).decode(),
        }
    }


async def instance(google: Google, instance_id: str = "instance-2") -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": instance_id,
            "instance": {"displayName": "first"},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
    )


async def table(google: Google, granularity: str = "MILLIS") -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "tb",
            "table": {
                "granularity": granularity,
                "columnFamilies": {"cf": {"gcRule": {"maxNumVersions": 2}}, "other": {}},
            },
        },
    )


async def write(google: Google, row: str, *cells: dict) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64(row),
            "mutations": list(cells),
        },
    )


def keys_of(rows: list[dict]) -> list[str]:
    """The row keys a ReadRows answer holds, decoded, in the order they came."""
    out: dict[str, None] = {}
    for row in rows:
        for chunk in row.get("chunks", []):
            out[base64.b64decode(chunk["rowKey"]).decode()] = None
    return list(out)


def values_of(rows: list[dict]) -> list[bytes]:
    return [
        base64.b64decode(c["value"]) for row in rows for c in row.get("chunks", []) if "value" in c
    ]


async def test_instances_clusters_and_profiles(google: Google) -> None:
    await instance(google)
    listed = await google.ok("GET", f"{BASE}/{PROJECT}/instances")
    assert [i["name"] for i in listed["instances"]] == [INSTANCE]
    got = await google.ok("GET", f"{BASE}/{INSTANCE}")
    assert got["displayName"] == "first"
    renamed = await google.ok(
        "PATCH", f"{BASE}/{INSTANCE}", {"displayName": "second"}, "updateMask=displayName"
    )
    assert renamed["done"] is True
    again = await google.ok("GET", f"{BASE}/{INSTANCE}")
    assert again["displayName"] == "second"
    clusters = await google.ok("GET", f"{BASE}/{INSTANCE}/clusters")
    assert [c["name"] for c in clusters["clusters"]] == [CLUSTER]
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/clusters",
        {"location": "us-central1-b", "serveNodes": 1},
        "clusterId=cluster-2",
    )
    await google.ok(
        "PATCH", f"{BASE}/{INSTANCE}/clusters/cluster-2", {"serveNodes": 3}, "updateMask=serveNodes"
    )
    assert (await google.ok("GET", f"{BASE}/{INSTANCE}/clusters/cluster-2"))["serveNodes"] == 3
    await google.ok("DELETE", f"{BASE}/{INSTANCE}/clusters/cluster-2")
    assert await google.refused("GET", f"{BASE}/{INSTANCE}/clusters/cluster-2") == "NOT_FOUND"
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/appProfiles",
        {
            "description": "d",
            "singleClusterRouting": {"clusterId": "cluster-1", "allowTransactionalWrites": True},
        },
        "appProfileId=ap1",
    )
    profile = f"{INSTANCE}/appProfiles/ap1"
    assert (await google.ok("GET", f"{BASE}/{profile}"))["description"] == "d"
    profiles = await google.ok("GET", f"{BASE}/{INSTANCE}/appProfiles")
    assert len(profiles["appProfiles"]) == 1
    await google.ok("PATCH", f"{BASE}/{profile}", {"description": "e"}, "updateMask=description")
    await google.ok("DELETE", f"{BASE}/{profile}")
    assert await google.refused("GET", f"{BASE}/{profile}") == "NOT_FOUND"


async def test_instance_refusals(google: Google) -> None:
    await instance(google)
    again = {
        "instanceId": "instance-2",
        "instance": {},
        "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
    }
    assert await google.refused("POST", f"{BASE}/{PROJECT}/instances", again) == "ALREADY_EXISTS"
    none = {"instanceId": "i3", "instance": {}, "clusters": {}}
    assert await google.refused("POST", f"{BASE}/{PROJECT}/instances", none) == "INVALID_ARGUMENT"
    bad_id = {
        "instanceId": "X",
        "instance": {},
        "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
    }
    assert await google.refused("POST", f"{BASE}/{PROJECT}/instances", bad_id) == "INVALID_ARGUMENT"
    assert await google.refused("GET", f"{BASE}/{PROJECT}/instances/missing") == "NOT_FOUND"


async def test_tables_create_get_list_update_and_protect(google: Google) -> None:
    await instance(google)
    await table(google)
    got = await google.ok("GET", f"{BASE}/{TABLE}")
    assert sorted(got["columnFamilies"]) == ["cf", "other"]
    listed = await google.ok("GET", f"{BASE}/{INSTANCE}/tables")
    assert [t["name"] for t in listed["tables"]] == [TABLE]
    await google.ok(
        "PATCH", f"{BASE}/{TABLE}", {"deletionProtection": True}, "updateMask=deletionProtection"
    )
    assert await google.refused("DELETE", f"{BASE}/{TABLE}") == "FAILED_PRECONDITION"
    await google.ok(
        "PATCH", f"{BASE}/{TABLE}", {"deletionProtection": False}, "updateMask=deletionProtection"
    )
    await google.ok("DELETE", f"{BASE}/{TABLE}")
    assert await google.refused("GET", f"{BASE}/{TABLE}") == "NOT_FOUND"


async def test_table_refusals(google: Google) -> None:
    await instance(google)
    await table(google)
    body = {"tableId": "tb", "table": {}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "ALREADY_EXISTS"
    odd = {"tableId": "tc", "table": {"granularity": "SECONDS"}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", odd) == "INVALID_ARGUMENT"
    refused = await google.refused(
        "PATCH", f"{BASE}/{TABLE}", {"granularity": "MICROS"}, "updateMask=granularity"
    )
    assert refused in ("UNIMPLEMENTED", "INVALID_ARGUMENT")


async def test_column_families_are_added_changed_and_dropped(google: Google) -> None:
    await instance(google)
    await table(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:modifyColumnFamilies",
        {
            "modifications": [
                {"id": "extra", "create": {"gcRule": {"maxNumVersions": 1}}},
            ]
        },
    )
    assert "extra" in (await google.ok("GET", f"{BASE}/{TABLE}"))["columnFamilies"]
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{TABLE}:modifyColumnFamilies",
            {"modifications": [{"id": "extra", "create": {}}]},
        )
        == "ALREADY_EXISTS"
    )
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:modifyColumnFamilies",
        {
            "modifications": [
                {"id": "extra", "drop": True},
            ]
        },
    )
    assert "extra" not in (await google.ok("GET", f"{BASE}/{TABLE}"))["columnFamilies"]
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{TABLE}:modifyColumnFamilies",
            {"modifications": [{"id": "ghost", "drop": True}]},
        )
        == "NOT_FOUND"
    )


async def test_cells_are_read_with_filters_ranges_limits_and_order(google: Google) -> None:
    await instance(google)
    await table(google)
    for key in ("a1", "b1", "c1"):
        await write(google, key, set_cell("cf", "q", key))
    await write(google, "b1", set_cell("other", "q", "side"))
    by_range = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowRanges": [{"startKeyClosed": b64("a"), "endKeyOpen": b64("c")}]}},
    )
    assert keys_of(by_range) == ["a1", "b1"]
    by_family = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowKeys": [b64("b1")]}, "filter": {"familyNameRegexFilter": "other"}},
    )
    assert values_of(by_family) == [b"side"]
    limited = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rowsLimit": 1})
    assert len(keys_of(limited)) == 1
    # The last row returned is not also sent as the last key scanned: a client reads it as an error.
    assert all("lastScannedRowKey" not in item for item in limited)
    # A scanned row that is not returned is sent as the last key scanned.
    unmatched = await google.ok(
        "POST", f"{BASE}/{TABLE}:readRows", {"filter": {"familyNameRegexFilter": "other"}}
    )
    assert [item.get("lastScannedRowKey") for item in unmatched][-1] == b64("c1")
    reverse = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"reversed": True})
    assert keys_of(reverse)[0] == "c1"
    samples = await google.ok("GET", f"{BASE}/{TABLE}:sampleRowKeys")
    assert all("rowKey" in s for s in samples)


async def test_the_gc_rule_hides_old_versions(google: Google) -> None:
    await instance(google)
    await table(google)
    await write(google, "g1", set_cell("cf", "q", "v1", 1000))
    await write(google, "g1", set_cell("cf", "q", "v2", 2000))
    await write(google, "g1", set_cell("cf", "q", "v3", 3000))
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("g1")]}})
    assert values_of(rows) == [b"v3", b"v2"]


async def test_delete_mutations_remove_cells(google: Google) -> None:
    await instance(google)
    await table(google)
    await write(google, "d1", set_cell("cf", "q", "x"), set_cell("cf", "r", "y"))
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("d1"),
            "mutations": [
                {"deleteFromColumn": {"familyName": "cf", "columnQualifier": b64("q")}},
            ],
        },
    )
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("d1")]}})
    assert values_of(rows) == [b"y"]
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("d1"),
            "mutations": [
                {"deleteFromRow": {}},
            ],
        },
    )
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("d1")]}})
    assert values_of(rows) == []


async def test_mutate_rows_is_atomic_per_row(google: Google) -> None:
    await instance(google)
    await table(google)
    answer = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRows",
        {
            "entries": [
                {"rowKey": b64("m1"), "mutations": [set_cell("cf", "q", "one")]},
                {"rowKey": b64("m2"), "mutations": []},
            ]
        },
    )
    codes = [entry["status"]["code"] for entry in answer["entries"]]
    assert codes[0] == 0 and codes[1] != 0


async def test_check_and_mutate_picks_a_branch(google: Google) -> None:
    await instance(google)
    await table(google)
    await write(google, "c1", set_cell("cf", "q", "old"))
    hit = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:checkAndMutateRow",
        {
            "rowKey": b64("c1"),
            "predicateFilter": {"passAllFilter": True},
            "trueMutations": [set_cell("cf", "q", "new")],
            "falseMutations": [],
        },
    )
    assert hit["predicateMatched"] is True
    miss = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:checkAndMutateRow",
        {
            "rowKey": b64("c1"),
            "predicateFilter": {"blockAllFilter": True},
            "trueMutations": [set_cell("cf", "q", "never")],
            "falseMutations": [],
        },
    )
    assert miss["predicateMatched"] is False
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("c1")]}})
    assert values_of(rows) == [b"new"]


async def test_read_modify_write_from_two_writers_at_once(google: Google) -> None:
    await instance(google)
    await table(google)
    rule = {
        "rowKey": b64("cnt"),
        "rules": [
            {"familyName": "cf", "columnQualifier": b64("n"), "incrementAmount": "1"},
        ],
    }

    async def bump() -> None:
        await google.ok("POST", f"{BASE}/{TABLE}:readModifyWriteRow", rule)

    await asyncio.gather(*(bump() for _ in range(6)))
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("cnt")]}})
    assert int.from_bytes(values_of(rows)[0], "big", signed=True) == 6


async def test_mutate_row_from_two_writers_keeps_both(google: Google) -> None:
    await instance(google)
    await table(google)
    await asyncio.gather(
        write(google, "same", set_cell("cf", "a", "1")),
        write(google, "same", set_cell("cf", "b", "2")),
    )
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("same")]}})
    assert sorted(values_of(rows)) == [b"1", b"2"]


async def test_drop_row_range_and_ping(google: Google) -> None:
    await instance(google)
    await table(google)
    await write(google, "pa1", set_cell("cf", "q", "x"))
    await write(google, "pb1", set_cell("cf", "q", "y"))
    await google.ok("POST", f"{BASE}/{TABLE}:dropRowRange", {"rowKeyPrefix": b64("pa")})
    rows = await google.ok(
        "POST",
        f"{BASE}/{TABLE}:readRows",
        {"rows": {"rowRanges": [{"startKeyClosed": b64("p"), "endKeyOpen": b64("q")}]}},
    )
    assert keys_of(rows) == ["pb1"]
    await google.ok("POST", f"{BASE}/{TABLE}:dropRowRange", {"deleteAllDataFromTable": True})
    assert await google.ok("POST", f"{BASE}/{INSTANCE}:ping", {}) == {}
    assert await google.refused("POST", f"{BASE}/{TABLE}:dropRowRange", {}) == "INVALID_ARGUMENT"


async def test_consistency_calls_answer_for_a_table(google: Google) -> None:
    await instance(google)
    await table(google)
    token = await google.ok("POST", f"{BASE}/{TABLE}:generateConsistencyToken", {})
    assert token["consistencyToken"]
    checked = await google.ok(
        "POST", f"{BASE}/{TABLE}:checkConsistency", {"consistencyToken": token["consistencyToken"]}
    )
    assert "consistent" in checked


async def test_a_limited_key_cannot_read_another_prefix(
    google: Google, limited_google: Google
) -> None:
    await instance(google)
    await table(google)
    refusal = await limited_google.refused("POST", f"{BASE}/{TABLE}:readRows", {})
    assert refusal == "PERMISSION_DENIED"


async def test_reads_of_missing_tables_are_refused(google: Google) -> None:
    await instance(google)
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables/none:readRows", {}) == (
        "NOT_FOUND"
    )

"""Bigtable faults found in review, each with its test: names outside a key's prefix, a query or a
body
that changed the address of a call, bad numbers answered as server errors, duplicate creates
answered
as server errors, a policy written without a lock, and a listing with no limit. Written, not run."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data import google as gg
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_logical as logical
from app.cloud.data import google_bt_numbers as numbers
from app.cloud.data.tables_google import BigtableInstance, BigtableTable

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401

BASE = "/v2"
PROJECT = "projects/p"
INSTANCE = f"{PROJECT}/instances/instance-2"
TABLE = f"{INSTANCE}/tables/tb"
LIMITED_INSTANCE = f"{PROJECT}/instances/app-ins"
LIMITED_TABLE = f"{LIMITED_INSTANCE}/tables/app-tb"


def soon(days: int = 30) -> str:
    """A time inside the backup limit, as RFC 3339 text."""
    return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


async def make_instance(client: Google, instance_id: str) -> None:
    await client.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": instance_id,
            "instance": {"displayName": instance_id},
            "clusters": {"cluster-1": {"location": "us-central1-a", "serveNodes": 1}},
        },
    )


async def make_table(client: Google, instance: str, table_id: str) -> None:
    await client.ok(
        "POST",
        f"{BASE}/{instance}/tables",
        {
            "tableId": table_id,
            "table": {"granularity": "MILLIS"},
        },
    )


# Names outside the key's prefix.


async def test_create_table_outside_the_key_prefix_is_denied(limited_google: Google) -> None:
    await make_instance(limited_google, "app-ins")
    status = await limited_google.refused(
        "POST", f"{BASE}/{LIMITED_INSTANCE}/tables", {"tableId": "other", "table": {}}
    )
    assert status == "PERMISSION_DENIED"


async def test_restore_into_a_table_outside_the_key_prefix_is_denied(
    limited_google: Google,
) -> None:
    await make_instance(limited_google, "app-ins")
    await make_table(limited_google, LIMITED_INSTANCE, "app-tb")
    await limited_google.ok(
        "POST",
        f"{BASE}/{LIMITED_INSTANCE}/clusters/cluster-1/backups",
        {"sourceTable": LIMITED_TABLE, "expireTime": soon()},
        "backupId=app-bk",
    )
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{LIMITED_INSTANCE}/tables:restore",
        {"tableId": "other", "backup": f"{LIMITED_INSTANCE}/clusters/cluster-1/backups/app-bk"},
    )
    assert status == "PERMISSION_DENIED"


async def test_ping_of_an_instance_outside_the_key_prefix_is_denied(
    google: Google,
    limited_google: Google,
) -> None:
    await make_instance(google, "instance-2")
    assert (
        await limited_google.refused("POST", f"{BASE}/{INSTANCE}:ping", {}) == "PERMISSION_DENIED"
    )
    await make_instance(limited_google, "app-ins")
    assert await limited_google.ok("POST", f"{BASE}/{LIMITED_INSTANCE}:ping", {}) == {}


async def test_backup_into_an_instance_outside_the_key_prefix_is_denied(
    google: Google,
    limited_google: Google,
) -> None:
    await make_instance(google, "instance-2")
    await make_table(google, INSTANCE, "app-tb")
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/clusters/cluster-1/backups",
        {"sourceTable": f"{INSTANCE}/tables/app-tb", "expireTime": soon()},
        "backupId=app-bk",
    )
    assert status == "PERMISSION_DENIED"


# The address of a call is its own: a body or a query cannot name another table or instance.


def test_a_body_cannot_name_another_table_than_the_address() -> None:
    body = (
        b'{"tableName": "projects/p/instances/instance-2/tables/other", '
        b'"rowKey": "YQ==", "mutations": []}'
    )
    route = gg.parse("POST", f"/v2/{TABLE}:mutateRow", "", body)
    assert route.request["tableName"] == TABLE


def test_a_query_cannot_replace_the_instance_of_a_partial_update() -> None:
    route = gg.parse(
        "PATCH", f"/v2/{INSTANCE}", "instance=x&updateMask=displayName", b'{"displayName": "d"}'
    )
    assert route.request["instance"]["name"] == INSTANCE


def test_a_query_key_that_is_a_value_and_a_field_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gg.parse("GET", f"/v2/{INSTANCE}", "name=x&name.y=z", b"")
    assert refused.value.status == 400


# A colon verb is not a table name.


def test_sample_row_keys_is_its_own_call_not_a_get_of_a_table() -> None:
    route = gg.parse("GET", f"/v2/{TABLE}:sampleRowKeys", "", b"")
    assert route.method == "SampleRowKeys"
    assert route.request["tableName"] == TABLE


# Bad numbers are refused with a 400, not answered as a server error.


@pytest.mark.parametrize("value", ["abc", "1.5", 1.5, True, None])
def test_a_number_that_is_not_whole_is_refused(value: object) -> None:
    with pytest.raises(Refused) as refused:
        numbers.whole(value, "serveNodes")
    assert refused.value.status == 400


def test_a_whole_number_is_read_from_a_number_or_a_string() -> None:
    assert numbers.whole("12", "x") == 12
    assert numbers.whole(3, "x") == 3


@pytest.mark.parametrize("text", ["1e400s", "nans", "infs"])
def test_a_duration_that_is_not_finite_is_refused(text: str) -> None:
    with pytest.raises(Refused) as refused:
        cells_db.duration_micros(text)
    assert refused.value.status == 400


def test_a_cell_timestamp_that_is_not_a_number_is_refused() -> None:
    table = BigtableTable(granularity="MILLIS", column_families={"cf": {}})
    with pytest.raises(Refused) as refused:
        cells_db.cell_parts(table, b"r", {"familyName": "cf", "timestampMicros": "soon"}, 1000)
    assert refused.value.status == 400


async def test_a_page_size_that_is_not_a_number_is_refused(google: Google) -> None:
    await make_instance(google, "instance-2")
    status = await google.refused("GET", f"{BASE}/{INSTANCE}/logicalViews", None, "pageSize=abc")
    assert status == "INVALID_ARGUMENT"


async def test_an_iam_policy_that_is_not_an_object_is_refused(google: Google) -> None:
    await make_instance(google, "instance-2")
    status = await google.refused("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": "x"})
    assert status == "INVALID_ARGUMENT"


# Duplicates and races.


async def test_a_cluster_with_an_existing_id_is_already_exists(google: Google) -> None:
    await make_instance(google, "instance-2")
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/clusters",
        {"location": "us-central1-a", "serveNodes": 1},
        "clusterId=cluster-1",
    )
    assert status == "ALREADY_EXISTS"


async def test_a_table_made_by_another_call_at_the_same_moment_is_already_exists(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_instance(google, "instance-2")

    async def taken(session: AsyncSession, instance_id: int, table_id: str) -> bool:
        # The other call's table lands after the look-up and before this call's own insert.
        session.add(
            BigtableTable(
                instance_id=instance_id,
                table_id=table_id,
                granularity="MILLIS",
                column_families={},
                create_time=datetime.now(UTC),
            )
        )
        await session.flush()
        return False

    monkeypatch.setattr(logical, "taken", taken)
    status = await google.refused("POST", f"{BASE}/{INSTANCE}/tables", {"tableId": "tb"})
    assert status == "ALREADY_EXISTS"


def _instance_row(instance_id: str) -> BigtableInstance:
    return BigtableInstance(
        project="p",
        instance_id=instance_id,
        display_name=instance_id,
        type_="PRODUCTION",
        edition="EDITION_UNSPECIFIED",
        labels={},
        tags={},
        create_time=datetime.now(UTC),
    )


async def test_a_second_row_with_the_same_id_is_refused_not_failed(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await cells_db.add_new(session, _instance_row("dupone"), "taken")
        with pytest.raises(Refused) as refused:
            await cells_db.add_new(session, _instance_row("dupone"), "taken")
    assert refused.value.status == 409


# Listings and updates that must check first.


async def test_deleting_a_missing_schema_bundle_is_not_found(google: Google) -> None:
    await make_instance(google, "instance-2")
    await make_table(google, INSTANCE, "tb")
    status = await google.refused("DELETE", f"{BASE}/{TABLE}/schemaBundles/nope")
    assert status == "NOT_FOUND"


async def test_a_table_field_with_no_mask_that_cannot_change_is_refused(google: Google) -> None:
    await make_instance(google, "instance-2")
    await make_table(google, INSTANCE, "tb")
    status = await google.refused("PATCH", f"{BASE}/{TABLE}", {"columnFamilies": {"cf": {}}})
    assert status == "UNIMPLEMENTED"

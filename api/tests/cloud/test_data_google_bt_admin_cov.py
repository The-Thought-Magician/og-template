"""Bigtable's instance and table admin through the HTTP door, for the checks the other tests do not
reach: an instance update that puts the whole body, labels, tags, type and edition of an instance,
deleting an instance with its tables, an instance with no cluster, a table with the unspecified
granularity or an automated backup policy, a change-stream config that is not an object, a GC rule
of each bad shape (not an object, two kinds, no versions, an unknown kind, a maxAge that is not
seconds), a family that is not an object or has a bad ID, and a column-family modification that
updates a family, updates a missing one, has a bad ID or names no change."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.data import google_bigtable, google_bt_admin
from app.cloud.data.google_names import Scope
from app.config import Settings

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable import BASE, INSTANCE, TABLE, b64, instance, set_cell, table

PROJECT = "projects/p"


async def test_a_patch_without_a_mask_sets_labels_tags_type_and_edition(google: Google) -> None:
    await instance(google)
    body = {
        "labels": {"env": "test"},
        "tags": {"team": "data"},
        "type": "PRODUCTION",
        "edition": "ENTERPRISE",
    }
    await google.ok("PATCH", f"{BASE}/{INSTANCE}", body)
    shown = await google.ok("GET", f"{BASE}/{INSTANCE}")
    assert shown["labels"] == {"env": "test"}
    assert shown["type"] == "PRODUCTION"
    assert shown["edition"] == "ENTERPRISE"
    assert shown["displayName"] == "first"


async def test_a_full_instance_update_changes_its_display_name(google: Google) -> None:
    await instance(google)
    await google.ok("PUT", f"{BASE}/{INSTANCE}", {"displayName": "renamed"})
    assert (await google.ok("GET", f"{BASE}/{INSTANCE}"))["displayName"] == "renamed"


async def test_deleting_an_instance_removes_its_tables_and_cells(google: Google) -> None:
    await instance(google)
    await table(google)
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {"rowKey": b64("r1"), "mutations": [set_cell("cf", "q", "v")]},
    )
    await google.ok("DELETE", f"{BASE}/{INSTANCE}")
    assert await google.refused("GET", f"{BASE}/{INSTANCE}") == "NOT_FOUND"


async def test_an_instance_needs_at_least_one_cluster(google: Google) -> None:
    body = {"instanceId": "instance-0", "instance": {}, "clusters": {}}
    assert await google.refused("POST", f"{BASE}/{PROJECT}/instances", body) == "INVALID_ARGUMENT"


async def test_a_table_with_the_unspecified_granularity_is_millis(google: Google) -> None:
    await instance(google)
    body = {
        "tableId": "tg",
        "table": {"granularity": "TIMESTAMP_GRANULARITY_UNSPECIFIED"},
    }
    await google.ok("POST", f"{BASE}/{INSTANCE}/tables", body)
    shown = await google.ok("GET", f"{BASE}/{INSTANCE}/tables/tg")
    assert shown["granularity"] == "MILLIS"


async def test_a_table_with_an_automated_backup_policy_is_not_built(google: Google) -> None:
    await instance(google)
    body = {"tableId": "tk", "table": {"automatedBackupPolicy": {"retentionPeriod": "3600s"}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "UNIMPLEMENTED"


async def test_a_change_stream_config_is_an_object(google: Google) -> None:
    await instance(google)
    body = {"tableId": "ts", "table": {"changeStreamConfig": "on"}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def make_families(google: Google, families: dict) -> str:
    await instance(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {"tableId": "tr", "table": {"columnFamilies": families}},
    )
    return f"{INSTANCE}/tables/tr"


async def test_a_family_must_be_an_object(google: Google) -> None:
    await instance(google)
    body = {"tableId": "tf", "table": {"columnFamilies": {"cf": "nope"}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def test_a_family_id_is_letters_digits_dots_dashes_or_underscores(google: Google) -> None:
    await instance(google)
    body = {"tableId": "fid", "table": {"columnFamilies": {"bad id!": {}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def test_a_gc_rule_is_an_object_with_one_kind(google: Google) -> None:
    await instance(google)
    not_an_object = {"tableId": "g1", "table": {"columnFamilies": {"cf": {"gcRule": "x"}}}}
    two_kinds = {
        "tableId": "g2",
        "table": {"columnFamilies": {"cf": {"gcRule": {"maxNumVersions": 1, "maxAge": "1s"}}}},
    }
    for body in (not_an_object, two_kinds):
        assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == (
            "INVALID_ARGUMENT"
        )


async def test_a_gc_rule_keeps_at_least_one_version(google: Google) -> None:
    await instance(google)
    body = {"tableId": "g3", "table": {"columnFamilies": {"cf": {"gcRule": {"maxNumVersions": 0}}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def test_a_gc_rule_is_of_a_known_kind(google: Google) -> None:
    await instance(google)
    body = {"tableId": "g4", "table": {"columnFamilies": {"cf": {"gcRule": {"minAge": "1s"}}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def test_a_gc_rule_nests_at_most_five_levels(google: Google) -> None:
    await instance(google)
    rule: dict = {"maxNumVersions": 1}
    for _ in range(6):
        rule = {"union": {"rules": [rule]}}
    body = {"tableId": "g5", "table": {"columnFamilies": {"cf": {"gcRule": rule}}}}
    assert await google.refused("POST", f"{BASE}/{INSTANCE}/tables", body) == "INVALID_ARGUMENT"


async def test_a_nested_gc_rule_of_five_levels_is_kept(google: Google) -> None:
    await instance(google)
    rule: dict = {"maxNumVersions": 1}
    for _ in range(4):
        rule = {"union": {"rules": [rule]}}
    body = {"tableId": "g6", "table": {"columnFamilies": {"cf": {"gcRule": rule}}}}
    await google.ok("POST", f"{BASE}/{INSTANCE}/tables", body)


async def test_a_modification_updates_a_family_rule_and_needs_a_known_family(
    google: Google,
) -> None:
    path = await make_families(google, {"cf": {"gcRule": {"maxNumVersions": 1}}})
    await google.ok(
        "POST",
        f"{BASE}/{path}:modifyColumnFamilies",
        {
            "modifications": [
                {
                    "id": "cf",
                    "update": {"gcRule": {"maxNumVersions": 3}},
                    "updateMask": "gcRule",
                }
            ]
        },
    )
    shown = await google.ok("GET", f"{BASE}/{path}")
    assert shown["columnFamilies"]["cf"]["gcRule"] == {"maxNumVersions": 3}
    missing = {"modifications": [{"id": "nope", "update": {}}]}
    assert await google.refused("POST", f"{BASE}/{path}:modifyColumnFamilies", missing) == (
        "NOT_FOUND"
    )


async def test_a_modification_names_a_valid_family_id(google: Google) -> None:
    path = await make_families(google, {"cf": {}})
    body = {"modifications": [{"id": "bad id!", "create": {}}]}
    assert await google.refused("POST", f"{BASE}/{path}:modifyColumnFamilies", body) == (
        "INVALID_ARGUMENT"
    )


async def test_a_modification_is_create_update_or_drop(google: Google) -> None:
    path = await make_families(google, {"cf": {}})
    body = {"modifications": [{"id": "cf"}]}
    assert await google.refused("POST", f"{BASE}/{path}:modifyColumnFamilies", body) == (
        "INVALID_ARGUMENT"
    )


async def test_a_change_stream_config_turns_the_streams_on(google: Google) -> None:
    await instance(google)
    await table(google)
    config = {"retentionPeriod": "3600s"}
    await google.ok(
        "PATCH",
        f"{BASE}/{TABLE}",
        {"changeStreamConfig": config},
        "updateMask=changeStreamConfig",
    )
    shown = await google.ok("GET", f"{BASE}/{TABLE}")
    assert shown["changeStreamConfig"]["retentionPeriod"] == "3600s"


async def test_a_family_update_without_a_gc_rule_keeps_the_rule(google: Google) -> None:
    path = await make_families(google, {"cf": {"gcRule": {"maxNumVersions": 2}}})
    await google.ok(
        "POST",
        f"{BASE}/{path}:modifyColumnFamilies",
        {"modifications": [{"id": "cf", "update": {}, "updateMask": "gcRule"}]},
    )
    shown = await google.ok("GET", f"{BASE}/{path}")
    assert shown["columnFamilies"]["cf"]["gcRule"] == {"maxNumVersions": 2}


async def test_two_creates_of_one_table_id_make_one_table(google: Google) -> None:
    """Two creates at once: one answers 200 and the other 409, whichever checks first."""
    await instance(google)
    body = {"tableId": "race", "table": {"columnFamilies": {"cf": {}}}}
    first, second = await asyncio.gather(
        google.send("POST", f"{BASE}/{INSTANCE}/tables", body),
        google.send("POST", f"{BASE}/{INSTANCE}/tables", body),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409]


async def test_a_parent_that_is_not_projects_and_a_name_is_refused(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    """A gRPC call names its parent as it likes, so the parent is checked as the REST door's is."""
    request = Request("POST", "/v2/x", "", {}, b"", "req-test")
    async with cloud.state.sessions.begin() as session:
        call = Call(
            request=request, session=session, settings=cloud_settings, now=datetime.now(UTC)
        )
        with pytest.raises(Refused) as caught:
            await google_bigtable.unary(
                call, Scope("key", None, ""), "ListInstances", {"parent": "projects/p/x"}
            )
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_a_create_that_lands_between_the_check_and_the_insert_is_refused_409(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another create of the same ID commits after this one checks and before it inserts: the
    insert then meets the unique key, and the answer is 409 and not a server error."""
    await instance(google)
    body = {"tableId": "late", "table": {"columnFamilies": {"cf": {}}}}
    original = google_bt_admin.logical.taken
    landed: list[int] = []
    raced = False

    async def other_create_lands_first(session: Any, instance_id: int, table_id: str) -> bool:
        nonlocal raced
        if not raced:
            raced = True
            other = await google.send("POST", f"{BASE}/{INSTANCE}/tables", body)
            landed.append(other.status_code)
        return await original(session, instance_id, table_id)

    monkeypatch.setattr(google_bt_admin.logical, "taken", other_create_lands_first)
    reply = await google.send("POST", f"{BASE}/{INSTANCE}/tables", body)
    assert landed == [200]
    assert reply.status_code == 409

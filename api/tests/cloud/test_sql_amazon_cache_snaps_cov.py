"""ElastiCache snapshots over the server's own routes, with a fake container driver: a name taken
twice, the sources that can be asked for, the names a key without a prefix sees, a snapshot that a
cache restore is still reading, and the two cases no route reaches: a cache with no data volume
and a snapshot with no backup volume, checked on the function with a stand-in session."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.cloud.call import Refused
from app.cloud.sql import amazon_cache_snaps
from app.cloud.sql.amazon_common import Ask
from app.cloud.sql.amazon_query import Params

from .test_sql_amazon_cache_cov import make_cache
from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the calls)
from .test_sql_amazon_snapshots_http import FakeDriver, fake  # noqa: F401  (the fake driver)


async def snapshot(sql_: SimpleNamespace, source: str, name: str) -> Any:
    return await ask(
        sql_.keyed, "elasticache", "CreateSnapshot", CacheClusterId=source, SnapshotName=name
    )


async def test_a_cache_snapshot_name_taken_twice_is_refused_the_second_time(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-snap-twice")
    assert (await snapshot(sql, "db-snap-twice", "db-snap-twice-1")).status == 200
    again = await snapshot(sql, "db-snap-twice", "db-snap-twice-1")
    assert again.status == 400
    assert again.code() == "SnapshotAlreadyExistsFault"


async def test_an_unknown_snapshot_source_is_refused(sql: SimpleNamespace) -> None:
    reply = await ask(sql.keyed, "elasticache", "DescribeSnapshots", SnapshotSource="nightly")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_system_snapshots_are_none_because_the_server_keeps_none(
    sql: SimpleNamespace,
) -> None:
    reply = await ask(sql.keyed, "elasticache", "DescribeSnapshots", SnapshotSource="system")
    assert reply.status == 200
    assert reply.root.findall(".//{*}Snapshot") == []


async def test_snapshots_are_filtered_by_the_cache_they_came_from(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-cache-a")
    await make_cache(sql, "db-cache-b")
    assert (await snapshot(sql, "db-cache-a", "db-cache-a-1")).status == 200
    assert (await snapshot(sql, "db-cache-b", "db-cache-b-1")).status == 200
    only_a = await ask(sql.keyed, "elasticache", "DescribeSnapshots", CacheClusterId="db-cache-a")
    names = [node.findtext("{*}SnapshotName") for node in only_a.root.findall(".//{*}Snapshot")]
    assert names == ["db-cache-a-1"]


async def test_one_snapshot_is_shown_by_its_name_and_a_missing_one_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-named")
    assert (await snapshot(sql, "db-named", "db-named-1")).status == 200
    shown = await ask(sql.keyed, "elasticache", "DescribeSnapshots", SnapshotName="db-named-1")
    assert shown.status == 200
    assert shown.text("CacheClusterId") == "db-named"
    missing = await ask(sql.keyed, "elasticache", "DescribeSnapshots", SnapshotName="db-named-2")
    assert missing.status == 404
    assert missing.code() == "SnapshotNotFoundFault"


async def test_a_key_with_no_prefix_sees_no_cache_snapshots(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-hide-cache")
    assert (await snapshot(sql, "db-hide-cache", "db-hide-cache-1")).status == 200
    seen = await ask(sql.keyed, "elasticache", "DescribeSnapshots")
    assert seen.text("SnapshotName") == "db-hide-cache-1"
    none = await ask(sql.bare, "elasticache", "DescribeSnapshots")
    assert none.status == 200
    assert none.root.findall(".//{*}Snapshot") == []


async def test_a_snapshot_a_cache_restore_is_reading_cannot_be_deleted(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-reading-cache")
    assert (await snapshot(sql, "db-reading-cache", "db-reading-cache-1")).status == 200
    restored = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-reading-copy",
        CacheNodeType="cache.t3.micro",
        Engine="valkey",
        EngineVersion="8.1",
        NumCacheNodes="1",
        SnapshotName="db-reading-cache-1",
    )
    assert restored.status == 200, restored.text("Message")
    reply = await ask(sql.keyed, "elasticache", "DeleteSnapshot", SnapshotName="db-reading-cache-1")
    assert reply.status == 400
    assert reply.code() == "InvalidSnapshotState"


class _Session:
    """Answers each scalar in order and records each delete; flush and add do nothing."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.deleted: list[object] = []

    async def scalar(self, statement: object) -> Any:
        return self.answers.pop(0)

    async def delete(self, row: object) -> None:
        self.deleted.append(row)

    async def flush(self) -> None:
        return None

    def add(self, row: object) -> None:
        return None


def _ask(session: _Session, params: dict[str, str]) -> Ask:
    call = SimpleNamespace(
        session=session,
        settings=SimpleNamespace(cloud_region="us-east-1", cloud_account_id="000000000000"),
        now=None,
    )
    caller = SimpleNamespace(sql_prefix="db-")
    return Ask(
        call=cast(Any, call),
        caller=cast(Any, caller),
        params=Params(params),
        kind="elasticache",
    )


async def test_a_cache_with_no_data_volume_cannot_be_saved() -> None:
    row = SimpleNamespace(name="db-empty", volume=None)
    with pytest.raises(Refused) as refused:
        await amazon_cache_snaps.write_snapshot(
            _ask(_Session([None]), {}), cast(Any, row), "db-empty-1"
        )
    assert refused.value.code == "InvalidCacheClusterState"


async def test_deleting_a_snapshot_with_no_backup_volume_removes_only_its_row() -> None:
    row = SimpleNamespace(
        name="db-bare-1",
        source="db-bare",
        engine="valkey",
        engine_version="8.1",
        instance_class="cache.t3.micro",
        status="available",
        tags={},
        volume=None,
        file="snap-1.rdb",
    )
    session = _Session([row, None])
    reply = await amazon_cache_snaps.delete_snapshot(_ask(session, {"SnapshotName": "db-bare-1"}))
    assert reply["Snapshot"]["SnapshotStatus"] == "deleted"
    assert session.deleted == [row]

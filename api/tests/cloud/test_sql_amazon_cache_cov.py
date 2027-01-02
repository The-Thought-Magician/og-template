"""ElastiCache cache clusters over the server's own routes, with a fake container driver: the
parameter group a cache shows, a restore that names a missing snapshot or one of another version,
a final snapshot at delete, the changes a modify makes (and those it does not), a reboot of the
one node, and a cache whose server does not answer."""

from types import SimpleNamespace
from typing import Any

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the calls)
from .test_sql_amazon_snapshots_http import FakeDriver, fake  # noqa: F401  (the fake driver)

CACHE = {
    "CacheNodeType": "cache.t3.micro",
    "Engine": "valkey",
    "EngineVersion": "8.1",
    "NumCacheNodes": "1",
}


async def create_cache(sql_: SimpleNamespace, name: str, **extra: str) -> Any:
    fields = CACHE | extra
    return await ask(sql_.keyed, "elasticache", "CreateCacheCluster", CacheClusterId=name, **fields)


async def make_cache(sql_: SimpleNamespace, name: str, **extra: str) -> None:
    made = await create_cache(sql_, name, **extra)
    assert made.status == 200, made.text("Message")
    # A describe moves a starting cache to available once its server answers PING.
    await ask(sql_.keyed, "elasticache", "DescribeCacheClusters", CacheClusterId=name)


async def test_a_cache_shows_the_parameter_group_it_was_made_with(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheParameterGroup",
        CacheParameterGroupName="db-shown-cg",
        CacheParameterGroupFamily="valkey8",
        Description="cache settings",
    )
    assert made.status == 200
    await make_cache(sql, "db-shown-cache", CacheParameterGroupName="db-shown-cg")
    shown = await ask(
        sql.keyed, "elasticache", "DescribeCacheClusters", CacheClusterId="db-shown-cache"
    )
    assert shown.text("CacheParameterGroupName") == "db-shown-cg"


async def test_an_unknown_parameter_group_of_a_cache_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    reply = await create_cache(sql, "db-nogroup", CacheParameterGroupName="db-no-such-cg")
    assert reply.status == 404
    assert reply.code() == "CacheParameterGroupNotFound"


async def test_a_restore_from_a_snapshot_that_is_not_there_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    reply = await create_cache(sql, "db-restore-none", SnapshotName="db-snap-none")
    assert reply.status == 404
    assert reply.code() == "SnapshotNotFoundFault"


async def test_a_restore_needs_a_snapshot_of_the_same_version(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-vers")
    saved = await ask(
        sql.keyed,
        "elasticache",
        "CreateSnapshot",
        CacheClusterId="db-vers",
        SnapshotName="db-vers-1",
    )
    assert saved.status == 200, saved.text("Message")
    reply = await create_cache(sql, "db-vers-copy", EngineVersion="8.0", SnapshotName="db-vers-1")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterCombination"


async def test_a_final_snapshot_is_saved_when_a_cache_is_deleted(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-last")
    gone = await ask(
        sql.keyed,
        "elasticache",
        "DeleteCacheCluster",
        CacheClusterId="db-last",
        FinalSnapshotIdentifier="db-last-final",
    )
    assert gone.status == 200, gone.text("Message")
    assert gone.text("CacheClusterStatus") == "deleting"
    listed = await ask(sql.keyed, "elasticache", "DescribeSnapshots", SnapshotName="db-last-final")
    assert listed.text("CacheClusterId") == "db-last"


async def test_a_final_snapshot_of_a_cache_that_is_not_available_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await create_cache(sql, "db-busy")
    assert made.status == 200, made.text("Message")
    reply = await ask(
        sql.keyed,
        "elasticache",
        "DeleteCacheCluster",
        CacheClusterId="db-busy",
        FinalSnapshotIdentifier="db-busy-final",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidCacheClusterState"


async def test_a_larger_node_type_makes_the_cache_again(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-bigger")
    changed = await ask(
        sql.keyed,
        "elasticache",
        "ModifyCacheCluster",
        CacheClusterId="db-bigger",
        CacheNodeType="cache.t3.small",
    )
    assert changed.status == 200, changed.text("Message")
    assert changed.text("CacheNodeType") == "cache.t3.small"
    assert changed.text("CacheClusterStatus") == "modifying"


async def test_an_unknown_node_type_is_refused_on_modify(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-odd")
    reply = await ask(
        sql.keyed,
        "elasticache",
        "ModifyCacheCluster",
        CacheClusterId="db-odd",
        CacheNodeType="cache.x9",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_a_parameter_group_change_makes_the_cache_again(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-regroup-cache")
    made = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheParameterGroup",
        CacheParameterGroupName="db-regroup-cg",
        CacheParameterGroupFamily="valkey8",
        Description="cache settings",
    )
    assert made.status == 200
    changed = await ask(
        sql.keyed,
        "elasticache",
        "ModifyCacheCluster",
        CacheClusterId="db-regroup-cache",
        CacheParameterGroupName="db-regroup-cg",
    )
    assert changed.status == 200, changed.text("Message")
    assert changed.text("CacheParameterGroupName") == "db-regroup-cg"
    assert changed.text("CacheClusterStatus") == "modifying"


async def test_a_modify_that_changes_nothing_keeps_the_cache_running(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-same")
    kept = await ask(
        sql.keyed, "elasticache", "ModifyCacheCluster", CacheClusterId="db-same", NumCacheNodes="1"
    )
    assert kept.status == 200, kept.text("Message")
    assert kept.text("CacheClusterStatus") == "available"


async def test_a_cache_has_one_node_so_another_count_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-count")
    reply = await ask(
        sql.keyed, "elasticache", "ModifyCacheCluster", CacheClusterId="db-count", NumCacheNodes="2"
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_a_reboot_names_the_one_node_and_no_other(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-node")
    other = await ask(
        sql.keyed,
        "elasticache",
        "RebootCacheCluster",
        CacheClusterId="db-node",
        **{"CacheNodeIdsToReboot.member.1": "0002"},
    )
    assert other.status == 400
    assert other.code() == "InvalidParameterValue"
    rebooted = await ask(
        sql.keyed,
        "elasticache",
        "RebootCacheCluster",
        CacheClusterId="db-node",
        **{"CacheNodeIdsToReboot.member.1": "0001"},
    )
    assert rebooted.status == 200, rebooted.text("Message")
    assert rebooted.text("CacheClusterStatus") == "rebooting"


async def test_a_cache_whose_server_does_not_answer_stays_starting(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await create_cache(sql, "db-quiet")
    assert made.status == 200, made.text("Message")
    fake.exit_code = 1
    waiting = await ask(
        sql.keyed, "elasticache", "DescribeCacheClusters", CacheClusterId="db-quiet"
    )
    assert waiting.text("CacheClusterStatus") == "creating"


async def test_a_cache_deleted_without_a_final_snapshot_is_gone_and_no_snapshot_is_made(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-drop")
    gone = await ask(sql.keyed, "elasticache", "DeleteCacheCluster", CacheClusterId="db-drop")
    assert gone.status == 200, gone.text("Message")
    assert gone.text("CacheClusterStatus") == "deleting"
    listed = await ask(sql.keyed, "elasticache", "DescribeSnapshots")
    assert listed.root.findall(".//{*}Snapshot") == []

"""The rules every RDS and ElastiCache call shares, over the server's own routes, with a fake
container driver: a key with no prefix sees no instance, a cache that does not exist is not found,
the instance and cache quotas, a marker that is not valid and the next marker of a long list, a
name of a cache that is taken, and the port an instance listens on."""

from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from app.cloud.sql import settings_sql_amazon

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import (  # noqa: F401  (the fake driver and its fixture)
    INSTANCE,
    FakeDriver,
    fake,
    make_instance,
)


@pytest.fixture
def small_quota(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CLOUD_SQL_MAX_INSTANCES", "1")
    settings_sql_amazon.sql_settings.cache_clear()
    yield
    settings_sql_amazon.sql_settings.cache_clear()


async def test_a_key_with_no_prefix_sees_no_instances(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-seen")
    seen = await ask(sql.keyed, "rds", "DescribeDBInstances")
    assert seen.text("DBInstanceIdentifier") == "db-seen"
    none = await ask(sql.bare, "rds", "DescribeDBInstances")
    assert none.status == 200
    assert none.root.findall(".//{*}DBInstance") == []


async def test_a_cache_that_does_not_exist_is_not_found(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed, "elasticache", "DescribeCacheClusters", CacheClusterId="db-never-cache"
    )
    assert reply.status == 404
    assert reply.code() == "CacheClusterNotFound"


async def test_the_instance_quota_is_kept_and_the_cache_quota_is_its_own_sentence(
    sql: SimpleNamespace, fake: FakeDriver, small_quota: None
) -> None:
    await make_instance(sql, "db-quota-one")
    full = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-quota-two",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
    )
    assert full.status == 400
    assert full.code() == "InstanceQuotaExceeded"
    cache = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-quota-cache",
        CacheNodeType="cache.t3.micro",
        Engine="valkey",
        NumCacheNodes="1",
    )
    assert cache.status == 400
    assert cache.code() == "ClusterQuotaForCustomerExceeded"


async def test_a_marker_that_is_not_base64_of_a_name_is_refused(sql: SimpleNamespace) -> None:
    for marker in ("a", "_w"):
        reply = await ask(sql.keyed, "rds", "DescribeDBParameterGroups", Marker=marker)
        assert reply.status == 400, marker
        assert reply.code() == "InvalidParameterValue"


async def test_a_long_list_gives_a_marker_and_the_marker_gives_the_rest(
    sql: SimpleNamespace,
) -> None:
    for number in range(21):
        made = await ask(
            sql.keyed,
            "rds",
            "CreateDBParameterGroup",
            DBParameterGroupName=f"db-list-{number:02d}",
            DBParameterGroupFamily="postgres17",
            Description="listed",
        )
        assert made.status == 200
    first = await ask(sql.keyed, "rds", "DescribeDBParameterGroups", MaxRecords="20")
    assert first.status == 200
    marker = first.text("Marker")
    assert marker is not None
    assert len(first.root.findall(".//{*}DBParameterGroup")) == 20
    rest = await ask(sql.keyed, "rds", "DescribeDBParameterGroups", Marker=marker)
    names = [node.text for node in rest.root.findall(".//{*}DBParameterGroupName")]
    assert names == ["db-list-20"]
    assert rest.text("Marker") is None


async def test_a_cache_name_taken_by_another_cache_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    fields = {
        "CacheNodeType": "cache.t3.micro",
        "Engine": "valkey",
        "NumCacheNodes": "1",
    }
    first = await ask(
        sql.keyed, "elasticache", "CreateCacheCluster", CacheClusterId="db-cache-x", **fields
    )
    assert first.status == 200, first.text("Message")
    again = await ask(
        sql.keyed, "elasticache", "CreateCacheCluster", CacheClusterId="db-cache-x", **fields
    )
    assert again.status == 400
    assert again.code() == "CacheClusterAlreadyExists"


async def test_an_instance_listens_on_the_port_asked_for_when_it_is_in_range(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-port",
        Port="26007",
        **INSTANCE,
    )
    assert made.status == 200, made.text("Message")
    assert made.text("Port") == "26007"


async def test_a_port_outside_the_range_is_refused(sql: SimpleNamespace, fake: FakeDriver) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-far",
        Port="30000",
        **INSTANCE,
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_a_port_already_taken_by_an_instance_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    first = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-port-a",
        Port="26011",
        **INSTANCE,
    )
    assert first.status == 200, first.text("Message")
    again = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-port-b",
        Port="26011",
        **INSTANCE,
    )
    assert again.status == 400
    assert again.code() == "InvalidParameterValue"

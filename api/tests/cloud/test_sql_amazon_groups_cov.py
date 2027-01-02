"""Parameter groups of RDS and ElastiCache over the server's own routes: a group found by name or
not found, a name made twice, the settings a group lists and which of them are its own, the changes
a modify takes and refuses, a reset, a delete of a group an instance uses, and the engine versions
that a filter leaves out."""

from types import SimpleNamespace
from typing import Any

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import INSTANCE, FakeDriver, fake  # noqa: F401  (the fake)


async def rds_group(sql_: SimpleNamespace, name: str) -> Any:
    return await ask(
        sql_.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName=name,
        DBParameterGroupFamily="postgres17",
        Description="settings",
    )


async def cache_group(sql_: SimpleNamespace, name: str) -> Any:
    return await ask(
        sql_.keyed,
        "elasticache",
        "CreateCacheParameterGroup",
        CacheParameterGroupName=name,
        CacheParameterGroupFamily="valkey8",
        Description="cache settings",
    )


async def test_a_group_is_shown_by_its_name_and_a_missing_one_is_not_found(
    sql: SimpleNamespace,
) -> None:
    assert (await rds_group(sql, "db-shown-pg")).status == 200
    shown = await ask(
        sql.keyed, "rds", "DescribeDBParameterGroups", DBParameterGroupName="db-shown-pg"
    )
    assert shown.status == 200
    assert shown.text("DBParameterGroupFamily") == "postgres17"
    assert shown.text("Description") == "settings"
    missing = await ask(
        sql.keyed, "rds", "DescribeDBParameterGroups", DBParameterGroupName="db-no-pg"
    )
    assert missing.status == 404
    assert missing.code() == "DBParameterGroupNotFound"
    cache_missing = await ask(
        sql.keyed, "elasticache", "DescribeCacheParameterGroups", CacheParameterGroupName="db-no-cg"
    )
    assert cache_missing.status == 404
    assert cache_missing.code() == "CacheParameterGroupNotFound"


async def test_a_name_made_twice_is_refused_the_second_time(sql: SimpleNamespace) -> None:
    assert (await rds_group(sql, "db-twice-pg")).status == 200
    again = await rds_group(sql, "db-twice-pg")
    assert again.status == 400
    assert again.code() == "DBParameterGroupAlreadyExists"


async def test_the_rds_settings_list_shows_the_set_ones_and_the_engine_defaults(
    sql: SimpleNamespace,
) -> None:
    await rds_group(sql, "db-settings-pg")
    await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-settings-pg",
        **{"Parameters.member.1.ParameterName": "statement_timeout"},
        **{"Parameters.member.1.ParameterValue": "5000"},
    )
    user = await ask(
        sql.keyed,
        "rds",
        "DescribeDBParameters",
        DBParameterGroupName="db-settings-pg",
        Source="user",
    )
    assert user.status == 200
    assert [node.text for node in user.root.findall(".//{*}ParameterName")] == ["statement_timeout"]
    assert user.text("ParameterValue") == "5000"
    defaults = await ask(
        sql.keyed,
        "rds",
        "DescribeDBParameters",
        DBParameterGroupName="db-settings-pg",
        Source="engine-default",
    )
    names = [node.text for node in defaults.root.findall(".//{*}ParameterName")]
    assert "statement_timeout" not in names
    assert "max_connections" in names


async def test_the_valkey_settings_list_gives_each_word_setting_its_words(
    sql: SimpleNamespace,
) -> None:
    await cache_group(sql, "db-settings-cg")
    listed = await ask(
        sql.keyed,
        "elasticache",
        "DescribeCacheParameters",
        CacheParameterGroupName="db-settings-cg",
    )
    assert listed.status == 200
    names = [node.text for node in listed.root.findall(".//{*}ParameterName")]
    assert "maxmemory-policy" in names
    assert "hz" in names
    words = [node.text for node in listed.root.findall(".//{*}AllowedValues")]
    assert any("allkeys-lru" in (value or "") for value in words)


async def test_a_setting_change_with_an_unlisted_field_is_refused(sql: SimpleNamespace) -> None:
    await rds_group(sql, "db-fields-pg")
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-fields-pg",
        **{"Parameters.member.1.ParameterName": "statement_timeout"},
        **{"Parameters.member.1.ParameterValue": "5000"},
        **{"Parameters.member.1.Source": "user"},
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_a_setting_change_with_no_value_is_refused(sql: SimpleNamespace) -> None:
    await rds_group(sql, "db-novalue-pg")
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-novalue-pg",
        **{"Parameters.member.1.ParameterName": "statement_timeout"},
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_a_modify_with_no_settings_in_it_is_refused(sql: SimpleNamespace) -> None:
    await rds_group(sql, "db-empty-pg")
    reply = await ask(
        sql.keyed, "rds", "ModifyDBParameterGroup", DBParameterGroupName="db-empty-pg"
    )
    assert reply.status == 400
    assert reply.code() == "MissingParameter"


async def test_a_reset_of_all_settings_and_a_reset_of_one_setting_both_keep_the_rest(
    sql: SimpleNamespace,
) -> None:
    await rds_group(sql, "db-reset-pg")
    for name, value in (("statement_timeout", "5000"), ("max_connections", "50")):
        await ask(
            sql.keyed,
            "rds",
            "ModifyDBParameterGroup",
            DBParameterGroupName="db-reset-pg",
            **{"Parameters.member.1.ParameterName": name},
            **{"Parameters.member.1.ParameterValue": value},
        )
    one = await ask(
        sql.keyed,
        "rds",
        "ResetDBParameterGroup",
        DBParameterGroupName="db-reset-pg",
        **{"Parameters.member.1.ParameterName": "statement_timeout"},
    )
    assert one.status == 200, one.text("Message")
    user = await ask(
        sql.keyed, "rds", "DescribeDBParameters", DBParameterGroupName="db-reset-pg", Source="user"
    )
    assert [node.text for node in user.root.findall(".//{*}ParameterName")] == ["max_connections"]
    every = await ask(
        sql.keyed,
        "rds",
        "ResetDBParameterGroup",
        DBParameterGroupName="db-reset-pg",
        ResetAllParameters="true",
    )
    assert every.status == 200
    cleared = await ask(
        sql.keyed, "rds", "DescribeDBParameters", DBParameterGroupName="db-reset-pg", Source="user"
    )
    assert cleared.root.findall(".//{*}ParameterName") == []


async def test_a_group_an_instance_uses_cannot_be_deleted_and_an_unused_one_can(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await rds_group(sql, "db-used-pg")
    await rds_group(sql, "db-unused-pg")
    made = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-user",
        DBParameterGroupName="db-used-pg",
        **INSTANCE,
    )
    assert made.status == 200, made.text("Message")
    busy = await ask(sql.keyed, "rds", "DeleteDBParameterGroup", DBParameterGroupName="db-used-pg")
    assert busy.status == 400
    assert busy.code() == "InvalidDBParameterGroupState"
    freed = await ask(
        sql.keyed, "rds", "DeleteDBParameterGroup", DBParameterGroupName="db-unused-pg"
    )
    assert freed.status == 200
    gone = await ask(
        sql.keyed, "rds", "DescribeDBParameterGroups", DBParameterGroupName="db-unused-pg"
    )
    assert gone.code() == "DBParameterGroupNotFound"


async def test_engine_versions_of_another_engine_are_none_and_the_default_only_is_one(
    sql: SimpleNamespace,
) -> None:
    other = await ask(sql.keyed, "rds", "DescribeDBEngineVersions", Engine="mysql")
    assert other.status == 200
    assert other.root.findall(".//{*}DBEngineVersion") == []
    only_default = await ask(
        sql.keyed, "rds", "DescribeDBEngineVersions", Engine="postgres", DefaultOnly="true"
    )
    assert [node.text for node in only_default.root.findall(".//{*}EngineVersion")] == ["17"]


async def test_engine_versions_filtered_by_version_give_only_that_version(
    sql: SimpleNamespace,
) -> None:
    listed = await ask(
        sql.keyed, "rds", "DescribeDBEngineVersions", Engine="postgres", EngineVersion="16"
    )
    assert [node.text for node in listed.root.findall(".//{*}EngineVersion")] == ["16"]

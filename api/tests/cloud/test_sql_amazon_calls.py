"""RDS and ElastiCache over the server's own routes: the sign-in, the refusals, the key prefix,
parameter groups and tags. Containers are off in these tests, so no call starts one; the create
of an instance is refused with the plain sentence. Written, not run."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
import pytest

from app.cloud.auth import add_key
from app.cloud.server import create_app
from app.config import Settings
from tests.reset import empty_tables

from .conftest import SECRET, Aws

FORM = {"content-type": "application/x-www-form-urlencoded; charset=utf-8"}


@dataclass(frozen=True)
class Reply:
    status: int
    root: ElementTree.Element

    def code(self) -> str:
        return self.root.findtext(".//{*}Code") or ""

    def text(self, name: str) -> str | None:
        return self.root.findtext(f".//{{*}}{name}")


async def ask(aws: Aws, service: str, action: str, **params: Any) -> Reply:
    body = urlencode({"Action": action, "Version": "2014-10-31", **params}).encode()
    response = await aws.send("POST", "/", body, dict(FORM), service)
    return Reply(response.status_code, ElementTree.fromstring(response.content))


@pytest.fixture
async def sql(tables: None, cloud_settings: Settings) -> AsyncIterator[SimpleNamespace]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        await add_key(session, SECRET, None, None, "test-sql", "test-sql-secret", sql_prefix="db-")
        await add_key(session, SECRET, None, None, "test-none", "test-none-secret")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield SimpleNamespace(
                keyed=Aws(http, "test-sql", "test-sql-secret"),
                bare=Aws(http, "test-none", "test-none-secret"),
            )


async def test_an_unknown_action_is_refused_in_the_cloud_shape(sql: SimpleNamespace) -> None:
    reply = await ask(sql.keyed, "rds", "NoSuchAction")
    assert reply.status == 400
    assert reply.code() == "InvalidAction"


async def test_a_real_action_not_run_here_says_so(sql: SimpleNamespace) -> None:
    reply = await ask(sql.keyed, "rds", "CreateDBProxy")
    assert reply.status == 400
    assert reply.code() == "UnsupportedOperation"


async def test_an_engine_other_than_ours_is_refused(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-one",
        DBInstanceClass="db.t3.micro",
        Engine="mysql",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_an_instance_is_refused_while_containers_are_off(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-one",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
    )
    assert reply.status == 400
    assert reply.code() == "UnsupportedOperation"


async def test_a_multi_az_copy_is_refused_not_ignored(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-one",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
        MultiAZ="true",
    )
    assert reply.status == 400
    assert reply.code() == "UnsupportedOperation"


async def test_a_key_with_no_prefix_creates_nothing(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.bare,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName="db-group",
        DBParameterGroupFamily="postgres17",
        Description="x",
    )
    assert reply.status == 403
    assert reply.code() == "AccessDenied"


async def test_a_parameter_group_is_made_read_and_changed_under_the_prefix(
    sql: SimpleNamespace,
) -> None:
    made = await ask(
        sql.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName="db-group",
        DBParameterGroupFamily="postgres17",
        Description="my settings",
    )
    assert made.status == 200
    changed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-group",
        **{
            "Parameters.Parameter.1.ParameterName": "statement_timeout",
            "Parameters.Parameter.1.ParameterValue": "5000",
        },
    )
    assert changed.status == 200
    shown = await ask(sql.keyed, "rds", "DescribeDBParameterGroups")
    assert shown.text("DBParameterGroupName") == "db-group"
    hidden = await ask(sql.bare, "rds", "DescribeDBParameterGroups")
    assert hidden.text("DBParameterGroupName") is None


async def test_a_setting_off_the_list_is_refused(sql: SimpleNamespace) -> None:
    await ask(
        sql.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName="db-two",
        DBParameterGroupFamily="postgres17",
        Description="x",
    )
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-two",
        **{
            "Parameters.Parameter.1.ParameterName": "fsync",
            "Parameters.Parameter.1.ParameterValue": "off",
        },
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_immediate_apply_is_refused_with_the_reason(sql: SimpleNamespace) -> None:
    await ask(
        sql.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName="db-three",
        DBParameterGroupFamily="postgres17",
        Description="x",
    )
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBParameterGroup",
        DBParameterGroupName="db-three",
        **{
            "Parameters.Parameter.1.ParameterName": "max_connections",
            "Parameters.Parameter.1.ParameterValue": "50",
            "Parameters.Parameter.1.ApplyMethod": "immediate",
        },
    )
    assert reply.status == 400
    assert reply.code() == "UnsupportedOperation"


async def test_tags_are_set_read_and_removed_by_arn(sql: SimpleNamespace) -> None:
    await ask(
        sql.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName="db-tags",
        DBParameterGroupFamily="postgres17",
        Description="x",
    )
    arn = "arn:aws:rds:us-east-1:000000000000:pg:db-tags"
    added = await ask(
        sql.keyed,
        "rds",
        "AddTagsToResource",
        ResourceName=arn,
        **{"Tags.Tag.1.Key": "team", "Tags.Tag.1.Value": "ops"},
    )
    assert added.status == 200
    listed = await ask(sql.keyed, "rds", "ListTagsForResource", ResourceName=arn)
    assert listed.text("Key") == "team"
    removed = await ask(
        sql.keyed, "rds", "RemoveTagsFromResource", ResourceName=arn, **{"TagKeys.member.1": "team"}
    )
    assert removed.status == 200
    after = await ask(sql.keyed, "rds", "ListTagsForResource", ResourceName=arn)
    assert after.text("Key") is None


async def test_a_wrong_region_in_an_arn_is_refused(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "ListTagsForResource",
        ResourceName="arn:aws:rds:eu-west-1:000000000000:pg:db-tags",
    )
    assert reply.status == 400


async def test_redis_is_refused_and_valkey_groups_are_made(sql: SimpleNamespace) -> None:
    refused = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-cache",
        CacheNodeType="cache.t3.micro",
        Engine="redis",
        NumCacheNodes="1",
    )
    assert refused.status == 400
    assert refused.code() == "InvalidParameterValue"
    made = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheParameterGroup",
        CacheParameterGroupName="db-cg",
        CacheParameterGroupFamily="valkey8",
        Description="cache settings",
    )
    assert made.status == 200
    assert made.text("CacheParameterGroupName") == "db-cg"

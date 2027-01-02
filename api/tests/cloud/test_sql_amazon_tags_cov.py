"""RDS tags by ARN over the server's own routes: an ARN that is not one of this service, a resource
type this service does not have, a name that is not there, and the tag limit. No container is
started; the parameter group is the resource."""

from types import SimpleNamespace

from .conftest import Aws
from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)

GROUP = "arn:aws:rds:us-east-1:000000000000:pg:db-tags"


async def make_group(keyed: Aws, name: str) -> None:
    made = await ask(
        keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName=name,
        DBParameterGroupFamily="postgres17",
        Description="x",
    )
    assert made.status == 200


async def test_a_resource_name_that_is_not_an_arn_is_refused_as_a_bad_value(
    sql: SimpleNamespace,
) -> None:
    reply = await ask(sql.keyed, "rds", "ListTagsForResource", ResourceName="db-tags")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_an_arn_with_a_resource_type_this_service_lacks_is_refused(
    sql: SimpleNamespace,
) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "ListTagsForResource",
        ResourceName="arn:aws:rds:us-east-1:000000000000:cluster:db-tags",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_an_arn_naming_no_resource_is_not_found(sql: SimpleNamespace) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "AddTagsToResource",
        ResourceName="arn:aws:rds:us-east-1:000000000000:pg:never-made",
        **{"Tags.Tag.1.Key": "team", "Tags.Tag.1.Value": "ops"},
    )
    assert reply.status == 404
    assert reply.code() == "ResourceNotFound"


async def test_an_elasticache_arn_that_is_not_one_is_refused_with_its_own_name(
    sql: SimpleNamespace,
) -> None:
    reply = await ask(sql.keyed, "elasticache", "ListTagsForResource", ResourceName="db-tags")
    assert reply.status == 400
    assert reply.code() == "InvalidARN"


async def test_a_resource_holds_at_most_fifty_tags_and_the_fifty_first_is_refused(
    sql: SimpleNamespace,
) -> None:
    await make_group(sql.keyed, "db-quota")
    arn = "arn:aws:rds:us-east-1:000000000000:pg:db-quota"
    full = {}
    for number in range(1, 51):
        full[f"Tags.Tag.{number}.Key"] = f"k{number}"
        full[f"Tags.Tag.{number}.Value"] = "v"
    first = await ask(sql.keyed, "rds", "AddTagsToResource", ResourceName=arn, **full)
    assert first.status == 200
    extra = await ask(
        sql.keyed,
        "rds",
        "AddTagsToResource",
        ResourceName=arn,
        **{"Tags.Tag.1.Key": "one-more", "Tags.Tag.1.Value": "v"},
    )
    assert extra.status == 400
    assert extra.code() == "TagQuotaPerResourceExceeded"
    listed = await ask(sql.keyed, "rds", "ListTagsForResource", ResourceName=arn)
    assert len(listed.root.findall(".//{*}Key")) == 50

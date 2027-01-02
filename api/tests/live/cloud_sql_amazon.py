# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official AWS SDK for Python (boto3) RDS and ElastiCache clients against a running
server.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud amazon --sql`
printed:

    AWS_SQL_URL              the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run:
    uv run --with boto3 python tests/live/cloud_sql_amazon.py
It makes and deletes its own parameter groups and tags, whose names start with "live-". The key
must have SQL prefix "" (every name) or a prefix that "live-" starts with. It starts no database and
no cache: containers are off unless the owner turned them on, and this script does not need them.
"""

import os
import sys
import uuid
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(name: str, run: Callable[[], None]) -> None:
    run()
    PASSED.append(name)
    print(f"passed: {name}")


def main() -> None:
    url = os.environ.get("AWS_SQL_URL")
    if not url:
        sys.exit("Set AWS_SQL_URL first; see the top of this file.")
    region = os.environ.get("AWS_REGION", "us-east-1")
    rds = boto3.client("rds", endpoint_url=url, region_name=region)
    cache = boto3.client("elasticache", endpoint_url=url, region_name=region)
    group = f"live-{uuid.uuid4().hex[:8]}"
    arn = f"arn:aws:rds:{region}:000000000000:pg:{group}"

    def rds_group() -> None:
        rds.create_db_parameter_group(
            DBParameterGroupName=group, DBParameterGroupFamily="postgres17", Description="live"
        )
        shown = rds.describe_db_parameter_groups(DBParameterGroupName=group)
        assert shown["DBParameterGroups"][0]["DBParameterGroupName"] == group

    def rds_settings() -> None:
        rds.modify_db_parameter_group(
            DBParameterGroupName=group,
            Parameters=[{"ParameterName": "statement_timeout", "ParameterValue": "5000"}],
        )
        rows = rds.describe_db_parameters(DBParameterGroupName=group, Source="user")["Parameters"]
        assert [row["ParameterName"] for row in rows] == ["statement_timeout"]

    def rds_tags() -> None:
        rds.add_tags_to_resource(ResourceName=arn, Tags=[{"Key": "team", "Value": "ops"}])
        tags = rds.list_tags_for_resource(ResourceName=arn)["TagList"]
        assert tags == [{"Key": "team", "Value": "ops"}]

    def refused_engine() -> None:
        try:
            rds.create_db_instance(
                DBInstanceIdentifier="live-db",
                DBInstanceClass="db.t3.micro",
                Engine="mysql",
                AllocatedStorage=20,
                MasterUsername="admin",
                MasterUserPassword="a-long-password",
            )
        except ClientError as error:
            assert error.response["Error"]["Code"] == "InvalidParameterValue"
            return
        raise AssertionError("mysql was accepted")

    def cache_group() -> None:
        name = f"live-{uuid.uuid4().hex[:8]}"
        cache.create_cache_parameter_group(
            CacheParameterGroupName=name, CacheParameterGroupFamily="valkey8", Description="live"
        )
        shown = cache.describe_cache_parameter_groups(CacheParameterGroupName=name)
        assert shown["CacheParameterGroups"][0]["CacheParameterGroupName"] == name
        cache.delete_cache_parameter_group(CacheParameterGroupName=name)

    def cleanup() -> None:
        rds.remove_tags_from_resource(ResourceName=arn, TagKeys=["team"])
        rds.delete_db_parameter_group(DBParameterGroupName=group)

    check("rds parameter group made and read", rds_group)
    check("rds parameter settings", rds_settings)
    check("rds tags", rds_tags)
    check("mysql refused", refused_engine)
    check("valkey parameter group", cache_group)
    check("cleanup", cleanup)
    print(f"{len(PASSED)} checks passed.")


if __name__ == "__main__":
    main()

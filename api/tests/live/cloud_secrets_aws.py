# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official AWS SDK for Python (boto3) Secrets Manager client against a running server.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud amazon` printed:

    AWS_SECRETS_URL          the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run:
    uv run --with boto3 python tests/live/cloud_secrets_aws.py
It makes and deletes its own secrets, whose names start with "live-". The key must have
secrets prefix "" (every name) or a prefix that "live-" starts with.
"""

import os
import sys
import uuid
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def refused(code: str, action: Callable[[], object]) -> None:
    """The call must fail with this error name."""
    try:
        action()
    except ClientError as error:
        if error.response["Error"]["Code"] == code:
            return
        raise
    raise AssertionError(f"expected {code}")


def main() -> None:
    client = boto3.client(
        "secretsmanager",
        endpoint_url=os.environ["AWS_SECRETS_URL"],
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    )
    name = f"live-{uuid.uuid4().hex[:12]}"
    state: dict[str, object] = {}

    def make() -> None:
        made = client.create_secret(
            Name=name,
            SecretString="one",
            Description="live check",
            Tags=[{"Key": "team", "Value": "ops"}],
        )
        state["arn"] = made["ARN"]

    def read() -> None:
        assert client.get_secret_value(SecretId=name)["SecretString"] == "one"

    def describe() -> None:
        described = client.describe_secret(SecretId=name)
        assert described["Description"] == "live check"
        assert described["Tags"] == [{"Key": "team", "Value": "ops"}]

    def put() -> None:
        state["second"] = client.put_secret_value(SecretId=name, SecretString="two")["VersionId"]
        assert client.get_secret_value(SecretId=name)["SecretString"] == "two"
        previous = client.get_secret_value(SecretId=name, VersionStage="AWSPREVIOUS")
        assert previous["SecretString"] == "one"

    def binary() -> None:
        client.put_secret_value(SecretId=name, SecretBinary=b"\x00\x01\xff")
        assert client.get_secret_value(SecretId=name)["SecretBinary"] == b"\x00\x01\xff"

    def update() -> None:
        client.update_secret(SecretId=name, Description="changed")
        assert client.describe_secret(SecretId=name)["Description"] == "changed"

    def stage() -> None:
        client.update_secret_version_stage(
            SecretId=name, VersionStage="MINE", MoveToVersionId=state["second"]
        )
        assert client.get_secret_value(SecretId=name, VersionStage="MINE")["SecretString"] == "two"
        client.update_secret_version_stage(
            SecretId=name, VersionStage="MINE", RemoveFromVersionId=state["second"]
        )

    def versions() -> None:
        listed = client.list_secret_version_ids(SecretId=name, IncludeDeprecated=True)
        assert len(listed["Versions"]) >= 2

    def listing() -> None:
        found = client.list_secrets(Filters=[{"Key": "name", "Values": ["live-"]}], MaxResults=100)
        assert name in [s["Name"] for s in found["SecretList"]]

    def batch() -> None:
        got = client.batch_get_secret_value(SecretIdList=[name, "live-missing-x"])
        assert [v["Name"] for v in got["SecretValues"]] == [name]
        assert got["Errors"][0]["ErrorCode"] == "ResourceNotFoundException"

    def tags() -> None:
        client.tag_resource(SecretId=name, Tags=[{"Key": "env", "Value": "test"}])
        client.untag_resource(SecretId=name, TagKeys=["env"])
        keys = [t["Key"] for t in client.describe_secret(SecretId=name)["Tags"]]
        assert keys == ["team"]

    def password() -> None:
        made = client.get_random_password(PasswordLength=24)
        assert len(made["RandomPassword"]) == 24

    def restore() -> None:
        client.delete_secret(SecretId=name, RecoveryWindowInDays=7)
        client.restore_secret(SecretId=name)
        assert "DeletedDate" not in client.describe_secret(SecretId=name)

    def delete() -> None:
        client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
        refused("ResourceNotFoundException", lambda: client.describe_secret(SecretId=name))

    def refusals() -> None:
        refused("InvalidRequestException", lambda: client.rotate_secret(SecretId=name))
        policy = '{"Version": "2012-10-17", "Statement": []}'
        refused(
            "InvalidRequestException",
            lambda: client.put_resource_policy(SecretId=name, ResourcePolicy=policy),
        )

    check("create secret", make)
    check("get secret value", read)
    check("describe secret", describe)
    check("put secret value keeps the previous version", put)
    check("binary value round trip", binary)
    check("update secret", update)
    check("update version stage", stage)
    check("list secret version ids", versions)
    check("list secrets with a filter", listing)
    check("batch get secret value", batch)
    check("tag and untag", tags)
    check("get random password", password)
    check("delete then restore", restore)
    check("force delete", delete)
    check("refused parts give a plain error", refusals)
    print(f"{len(PASSED)} checks passed")


if __name__ == "__main__":
    main()

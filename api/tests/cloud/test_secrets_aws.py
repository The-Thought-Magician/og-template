"""Amazon's Secrets Manager operations: names, values, versions and labels, deletion windows,
tags, lists and batch reads, key prefixes, random passwords, and the refusals of the parts this
server does not have. No cloud is called; every key is made in the test."""

import base64
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from app.cloud import secret_store
from app.cloud.auth import add_key
from app.models import CloudSecret, CloudSecretVersion

from .conftest import SECRET, Aws, Refused

SECRETS = ("test-secrets", "test-secrets-secret")
APP = ("test-app-secrets", "test-app-secret")
ARN = re.compile(r"arn:aws:secretsmanager:us-east-1:000000000000:secret:(.+)-([A-Za-z0-9]{6})")
JSON = {"content-type": "application/x-amz-json-1.1"}


@pytest.fixture
async def keys(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, *SECRETS, secret_prefix="")
        await add_key(session, SECRET, None, None, *APP, secret_prefix="app-")


@pytest.fixture
async def sm(aws: Aws, keys: None) -> Aws:
    return Aws(aws.http, *SECRETS)


@pytest.fixture
async def app_sm(aws: Aws, keys: None) -> Aws:
    return Aws(aws.http, *APP)


async def call(client: Aws, op: str, **params: object) -> dict[str, Any]:
    body = json.dumps(params).encode()
    headers = JSON | {"x-amz-target": f"secretsmanager.{op}"}
    response = await client.send("POST", "/", body, headers, "secretsmanager")
    data: dict[str, Any] = response.json() if response.content else {}
    if response.status_code != 200:
        raise Refused(data["__type"], response.status_code, data["Message"])
    return data


async def fails(client: Aws, op: str, **params: object) -> str:
    """The error name the call gets."""
    with pytest.raises(Refused) as raised:
        await call(client, op, **params)
    return raised.value.code


async def raw(client: Aws, body: bytes) -> httpx.Response:
    headers = JSON | {"x-amz-target": "secretsmanager.ListSecrets"}
    return await client.send("POST", "/", body, headers, "secretsmanager")


async def edit(cloud: FastAPI, name: str, **values: object) -> None:
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudSecret).where(CloudSecret.name == name).values(**values))


async def edit_version(cloud: FastAPI, version_name: str, **values: object) -> None:
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudSecretVersion)
            .where(CloudSecretVersion.name == version_name)
            .values(**values)
        )


async def add_old_versions(cloud: FastAPI, name: str, count: int, first: int) -> None:
    """Deprecated versions, made two days ago, with no value: the ones Amazon removes."""
    async with cloud.state.sessions.begin() as session:
        secret = await session.scalar(select(CloudSecret).where(CloudSecret.name == name))
        assert secret is not None
        for number in range(first, first + count):
            session.add(
                CloudSecretVersion(
                    secret_id=secret.id,
                    name=str(uuid.uuid4()),
                    number=number,
                    state="enabled",
                    labels={"stages": []},
                    settings={"kind": "string"},
                    value=None,
                    created_at=datetime.now(UTC) - timedelta(days=2),
                )
            )


async def make(client: Aws, name: str, value: str = "one", **extra: object) -> dict[str, Any]:
    return await call(client, "CreateSecret", Name=name, SecretString=value, **extra)


async def count_versions(cloud: FastAPI, name: str) -> int:
    async with cloud.state.sessions.begin() as session:
        secret = await session.scalar(select(CloudSecret).where(CloudSecret.name == name))
        assert secret is not None
        found = await session.scalars(
            select(CloudSecretVersion).where(CloudSecretVersion.secret_id == secret.id)
        )
        return len(list(found))


# Names, ARNs and the key prefixes.


async def test_a_list_on_an_empty_store_is_empty(sm: Aws) -> None:
    assert await call(sm, "ListSecrets") == {"SecretList": []}


async def test_the_arn_and_the_name_round_trip(sm: Aws) -> None:
    made = await make(sm, "team/db.pass", "s3cret", Description="db", Type="db")
    assert made["Name"] == "team/db.pass"
    assert ARN.fullmatch(made["ARN"])
    assert len(made["VersionId"]) == 36
    described = await call(sm, "DescribeSecret", SecretId="team/db.pass")
    assert described["Description"] == "db"
    assert described["Type"] == "db"
    assert described["RotationEnabled"] is False
    assert described["SecretVersionsToStages"] == {made["VersionId"]: ["AWSCURRENT"]}
    assert described["CreatedDate"] > 0
    assert "DeletedDate" not in described


async def test_a_full_arn_and_a_partial_arn_find_the_secret(sm: Aws) -> None:
    made = await make(sm, "one")
    full = await call(sm, "GetSecretValue", SecretId=made["ARN"])
    assert full["SecretString"] == "one"
    partial = made["ARN"].rsplit("-", 1)[0]
    assert (await call(sm, "DescribeSecret", SecretId=partial))["Name"] == "one"


async def test_an_arn_of_another_account_region_or_suffix_is_not_found(sm: Aws) -> None:
    made = await make(sm, "one")
    other_account = made["ARN"].replace("000000000000", "111111111111")
    other_region = made["ARN"].replace("us-east-1", "eu-west-1")
    wrong_suffix = made["ARN"].rsplit("-", 1)[0] + "-000000"
    for arn in (other_account, other_region, wrong_suffix):
        assert await fails(sm, "DescribeSecret", SecretId=arn) == "ResourceNotFoundException"
    for arn in (
        "arn:aws:secretsmanager:us-east-1:000000000000:secret",
        "arn:aws:kms:us-east-1:000000000000:secret:one",
        "arn:aws:secretsmanager:us-east-1:000000000000:key:one",
    ):
        assert await fails(sm, "DescribeSecret", SecretId=arn) == "ResourceNotFoundException"


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("bad name", "InvalidParameterException"),
        ("no\x00nul", "InvalidParameterException"),
        ("", "ValidationException"),
        ("a" * 513, "ValidationException"),
    ],
)
async def test_a_bad_name_is_refused(sm: Aws, name: str, code: str) -> None:
    assert await fails(sm, "CreateSecret", Name=name, SecretString="x") == code


async def test_a_name_is_required_and_must_be_a_string(sm: Aws) -> None:
    assert await fails(sm, "CreateSecret", SecretString="x") == "ValidationException"
    assert await fails(sm, "CreateSecret", Name=7, SecretString="x") == "ValidationException"


async def test_a_key_outside_its_prefix_is_not_allowed_on_any_call(app_sm: Aws, sm: Aws) -> None:
    await make(sm, "other")
    await make(app_sm, "app-mine")
    denied = "AccessDeniedException"
    assert await fails(app_sm, "GetSecretValue", SecretId="other") == denied
    assert await fails(app_sm, "DescribeSecret", SecretId="other") == denied
    assert await fails(app_sm, "CreateSecret", Name="other", SecretString="x") == denied
    assert await fails(app_sm, "PutSecretValue", SecretId="other", SecretString="x") == denied
    assert await fails(app_sm, "UpdateSecret", SecretId="other", Description="d") == denied
    assert await fails(app_sm, "DeleteSecret", SecretId="other") == denied
    assert await fails(app_sm, "RestoreSecret", SecretId="other") == denied
    assert await fails(app_sm, "TagResource", SecretId="other", Tags=[]) == denied
    assert await fails(app_sm, "UntagResource", SecretId="other", TagKeys=["a"]) == denied
    assert await fails(app_sm, "ListSecretVersionIds", SecretId="other") == denied
    stage = {"SecretId": "other", "VersionStage": "AWSCURRENT", "MoveToVersionId": "x" * 32}
    assert await fails(app_sm, "UpdateSecretVersionStage", **stage) == denied
    assert (await call(app_sm, "GetSecretValue", SecretId="app-mine"))["SecretString"] == "one"


async def test_a_key_with_no_prefix_sees_no_secret_and_learns_nothing(aws: Aws) -> None:
    assert await call(aws, "ListSecrets") == {"SecretList": []}
    assert await fails(aws, "GetSecretValue", SecretId="x") == "AccessDeniedException"


async def test_a_list_shows_only_what_the_key_may_see(sm: Aws, app_sm: Aws) -> None:
    await make(sm, "other")
    await make(sm, "app-shared")
    await make(app_sm, "app-mine")
    names = {s["Name"] for s in (await call(app_sm, "ListSecrets"))["SecretList"]}
    assert names == {"app-shared", "app-mine"}


# Making a secret.


async def test_a_secret_can_be_made_with_a_binary_value(sm: Aws) -> None:
    data = bytes(range(256))
    made = await call(sm, "CreateSecret", Name="bin", SecretBinary=base64.b64encode(data).decode())
    got = await call(sm, "GetSecretValue", SecretId="bin", VersionId=made["VersionId"])
    assert base64.b64decode(got["SecretBinary"]) == data
    assert "SecretString" not in got


async def test_a_secret_can_be_made_with_no_value_and_given_one_later(sm: Aws) -> None:
    made = await call(sm, "CreateSecret", Name="empty")
    assert "VersionId" not in made
    assert await fails(sm, "GetSecretValue", SecretId="empty") == "ResourceNotFoundException"
    await call(sm, "PutSecretValue", SecretId="empty", SecretString="now")
    assert (await call(sm, "GetSecretValue", SecretId="empty"))["SecretString"] == "now"


async def test_a_value_is_one_string_or_one_binary_and_must_be_valid(sm: Aws) -> None:
    both = {"SecretString": "a", "SecretBinary": "YQ=="}
    assert await fails(sm, "CreateSecret", Name="x", **both) == "InvalidRequestException"
    bad_base64 = {"SecretBinary": "not base64!"}
    assert await fails(sm, "CreateSecret", Name="x", **bad_base64) == "InvalidParameterException"
    too_long = base64.b64encode(b"x" * 65537).decode()
    assert await fails(sm, "CreateSecret", Name="x", SecretBinary=too_long) == "ValidationException"
    empty = {"SecretString": ""}
    assert await fails(sm, "CreateSecret", Name="x", **empty) == "ValidationException"
    assert await fails(sm, "CreateSecret", Name="x", SecretString="é\ud800") == (
        "InvalidParameterException"
    )
    huge = {"SecretString": "x" * 65537}
    assert await fails(sm, "CreateSecret", Name="x", **huge) == "ValidationException"


async def test_a_nul_character_in_a_value_is_kept(sm: Aws) -> None:
    await make(sm, "nul", "a\x00b")
    assert (await call(sm, "GetSecretValue", SecretId="nul"))["SecretString"] == "a\x00b"


async def test_a_secret_made_twice_is_refused_unless_the_retry_matches(sm: Aws) -> None:
    token = "t" * 32
    first = await make(sm, "twice", "v", ClientRequestToken=token)
    again = await make(sm, "twice", "v", ClientRequestToken=token)
    assert again["VersionId"] == first["VersionId"] == token
    assert await fails(sm, "CreateSecret", Name="twice", SecretString="other") == (
        "ResourceExistsException"
    )
    other = await fails(
        sm, "CreateSecret", Name="twice", SecretString="v", ClientRequestToken="u" * 32
    )
    assert other == "ResourceExistsException"
    no_token = await fails(sm, "CreateSecret", Name="twice")
    assert no_token == "ResourceExistsException"


async def test_a_retry_with_the_same_token_and_another_kind_is_refused(sm: Aws) -> None:
    token = "k" * 32
    await make(sm, "kind", "text", ClientRequestToken=token)
    binary = base64.b64encode(b"text").decode()
    code = await fails(
        sm, "CreateSecret", Name="kind", SecretBinary=binary, ClientRequestToken=token
    )
    assert code == "ResourceExistsException"


async def test_a_name_of_a_secret_scheduled_for_deletion_is_not_taken(sm: Aws) -> None:
    await make(sm, "planned")
    await call(sm, "DeleteSecret", SecretId="planned")
    assert await fails(sm, "CreateSecret", Name="planned") == "InvalidRequestException"


async def test_a_name_of_a_secret_past_its_time_is_taken_again(sm: Aws, cloud: FastAPI) -> None:
    await make(sm, "gone", "old")
    await call(sm, "DeleteSecret", SecretId="gone", ForceDeleteWithoutRecovery=True)
    made = await make(sm, "gone", "new")
    assert made["Name"] == "gone"
    assert (await call(sm, "GetSecretValue", SecretId="gone"))["SecretString"] == "new"


async def test_a_name_taken_during_the_call_is_refused_by_the_database(
    sm: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make(sm, "raced")

    async def nothing_found(session: object, cloud: str, scope: str, name: str) -> None:
        return None

    monkeypatch.setattr(secret_store, "lock", nothing_found)
    assert await fails(sm, "CreateSecret", Name="raced", SecretString="x") == (
        "ResourceExistsException"
    )


async def test_the_parts_this_server_does_not_have_are_refused_on_create(sm: Aws) -> None:
    assert await fails(sm, "CreateSecret", Name="k", KmsKeyId="key") == "InvalidRequestException"
    replica = [{"Region": "eu-west-1"}]
    assert await fails(sm, "CreateSecret", Name="r", AddReplicaRegions=replica) == (
        "InvalidRequestException"
    )
    assert await fails(sm, "CreateSecret", Name="f", ForceOverwriteReplicaSecret=True) == (
        "InvalidRequestException"
    )
    arn = "arn:aws:secretsmanager:us-east-1:111111111111:secret:x-abcdef"
    assert await fails(sm, "CreateSecret", Name="c", CrossAccountPrimaryARN=arn) == (
        "InvalidRequestException"
    )
    # Empty or false is the default, and is not a use of the part.
    await call(sm, "CreateSecret", Name="plain", KmsKeyId="", ForceOverwriteReplicaSecret=False)


@pytest.mark.parametrize(
    "operation",
    [
        "ReplicateSecretToRegions",
        "RemoveRegionsFromReplication",
        "StopReplicationToReplica",
        "AssociateCrossAccountReplica",
        "DisassociateCrossAccountReplica",
        "PutResourcePolicy",
        "GetResourcePolicy",
        "DeleteResourcePolicy",
        "ListResourcePolicies",
        "ValidateResourcePolicy",
        "RotateSecret",
        "CancelRotateSecret",
    ],
)
async def test_an_operation_this_server_does_not_have_is_refused_in_a_plain_sentence(
    sm: Aws, operation: str
) -> None:
    with pytest.raises(Refused) as raised:
        await call(sm, operation, SecretId="x")
    assert raised.value.code == "InvalidRequestException"


async def test_an_unknown_operation_and_a_bad_body_are_refused(sm: Aws) -> None:
    assert await fails(sm, "NoSuchOperation") == "InvalidAction"
    assert (await raw(sm, b"[1]")).json()["__type"] == "SerializationException"
    assert (await raw(sm, b"{not json")).json()["__type"] == "SerializationException"
    empty = await raw(sm, b"   ")
    assert empty.status_code == 200
    assert empty.json()["SecretList"] == []


# Describe, list, delete, restore.


async def test_describe_shows_the_tags_and_the_time_of_deletion(sm: Aws) -> None:
    await make(sm, "tagged", Tags=[{"Key": "team", "Value": "ops"}, {"Key": "empty"}])
    described = await call(sm, "DescribeSecret", SecretId="tagged")
    assert described["Tags"] == [{"Key": "team", "Value": "ops"}, {"Key": "empty", "Value": ""}]
    assert "Description" not in described
    assert "Type" not in described
    await call(sm, "DeleteSecret", SecretId="tagged")
    assert (await call(sm, "DescribeSecret", SecretId="tagged"))["DeletedDate"] > 0


async def test_a_tag_key_given_twice_or_a_nul_tag_is_refused(sm: Aws) -> None:
    twice = [{"Key": "a"}, {"Key": "a", "Value": "b"}]
    assert await fails(sm, "CreateSecret", Name="t", Tags=twice) == "InvalidParameterException"
    nul = [{"Key": "a\x00"}]
    assert await fails(sm, "CreateSecret", Name="t", Tags=nul) == "InvalidParameterException"
    assert await fails(sm, "CreateSecret", Name="t", Tags="nope") == "ValidationException"
    assert await fails(sm, "CreateSecret", Name="t", Tags=["nope"]) == "ValidationException"
    assert await fails(sm, "CreateSecret", Name="t", Tags=[{"Value": "x"}]) == "ValidationException"
    assert await fails(sm, "CreateSecret", Name="t", Tags=[{"Key": 1}]) == "ValidationException"
    bad_value = [{"Key": "a", "Value": 4}]
    assert await fails(sm, "CreateSecret", Name="t", Tags=bad_value) == "ValidationException"


async def test_a_flag_of_the_wrong_kind_is_refused(sm: Aws) -> None:
    assert await fails(sm, "ListSecrets", IncludePlannedDeletion="yes") == "ValidationException"
    assert await fails(sm, "ListSecrets", MaxResults=True) == "ValidationException"
    assert await fails(sm, "ListSecrets", MaxResults=101) == "ValidationException"
    assert await fails(sm, "ListSecrets", SortBy="color") == "ValidationException"
    assert await fails(sm, "ListSecrets", SortOrder="up") == "ValidationException"


async def test_a_list_can_be_sorted_and_paged_in_both_orders(sm: Aws) -> None:
    for name in ("b", "a", "d", "c"):
        await make(sm, name)
    first = await call(sm, "ListSecrets", MaxResults=2, SortBy="name")
    assert [s["Name"] for s in first["SecretList"]] == ["a", "b"]
    second = await call(
        sm, "ListSecrets", MaxResults=2, SortBy="name", NextToken=first["NextToken"]
    )
    assert [s["Name"] for s in second["SecretList"]] == ["c", "d"]
    assert "NextToken" not in second
    desc = await call(sm, "ListSecrets", MaxResults=3, SortBy="name", SortOrder="desc")
    assert [s["Name"] for s in desc["SecretList"]] == ["d", "c", "b"]
    rest = await call(
        sm, "ListSecrets", SortBy="name", SortOrder="desc", NextToken=desc["NextToken"]
    )
    assert [s["Name"] for s in rest["SecretList"]] == ["a"]
    by_changed = await call(sm, "ListSecrets", SortBy="last-changed-date")
    assert len(by_changed["SecretList"]) == 4
    by_created = await call(sm, "ListSecrets", SortBy="created-date", SortOrder="asc")
    assert len(by_created["SecretList"]) == 4
    by_access = await call(sm, "ListSecrets", SortBy="last-accessed-date")
    assert len(by_access["SecretList"]) == 4


async def test_a_next_token_is_refused_when_changed_or_used_for_another_list(sm: Aws) -> None:
    for name in ("a", "b", "c"):
        await make(sm, name)
    page = await call(sm, "ListSecrets", MaxResults=1, SortBy="name")
    token = page["NextToken"]
    assert await fails(sm, "ListSecrets", NextToken=token + "x") == "InvalidNextTokenException"
    assert await fails(sm, "ListSecrets", NextToken="not a token") == "InvalidNextTokenException"
    other = {"SortBy": "name", "SortOrder": "desc", "NextToken": token}
    assert await fails(sm, "ListSecrets", **other) == "InvalidNextTokenException"
    resumed = await call(sm, "ListSecrets", MaxResults=1, NextToken=token, SortBy="name")
    assert [s["Name"] for s in resumed["SecretList"]] == ["b"]


async def test_a_list_filters_by_each_field(sm: Aws) -> None:
    await make(sm, "prod/db", Description="main database", Tags=[{"Key": "env", "Value": "prod"}])
    await make(sm, "dev/db", Tags=[{"Key": "team", "Value": "ops"}])
    await make(sm, "plain")

    async def names(*filters: tuple[str, list[str]]) -> list[str]:
        items = [{"Key": key, "Values": values} for key, values in filters]
        found = await call(sm, "ListSecrets", Filters=items)
        return sorted(s["Name"] for s in found["SecretList"])

    assert await names(("name", ["prod"])) == ["prod/db"]
    assert await names(("description", ["main"])) == ["prod/db"]
    assert await names(("tag-key", ["team"])) == ["dev/db"]
    assert await names(("tag-value", ["pro"])) == ["prod/db"]
    assert await names(("primary-region", ["us-"])) == ["dev/db", "plain", "prod/db"]
    assert await names(("primary-region", ["eu-"])) == []
    assert await names(("owning-service", ["x"])) == []
    assert await names(("all", ["ops"])) == ["dev/db"]
    assert await names(("all", ["main"])) == ["prod/db"]
    assert await names(("name", ["prod"]), ("tag-key", ["team"])) == []
    assert await names(("name", ["prod", "dev"])) == ["dev/db", "prod/db"]


@pytest.mark.parametrize(
    "filters",
    [
        "nope",
        [1],
        [{"Key": "colour", "Values": ["x"]}],
        [{"Key": "name"}],
        [{"Key": "name", "Values": []}],
        [{"Key": "name", "Values": ["x"]}] * 11,
    ],
)
async def test_a_bad_filter_is_refused(sm: Aws, filters: object) -> None:
    assert await fails(sm, "ListSecrets", Filters=filters) == "ValidationException"


async def test_planned_deletion_is_hidden_unless_asked_for(sm: Aws) -> None:
    await make(sm, "keep")
    await make(sm, "planned")
    await call(sm, "DeleteSecret", SecretId="planned")
    visible = await call(sm, "ListSecrets")
    assert [s["Name"] for s in visible["SecretList"]] == ["keep"]
    with_planned = await call(sm, "ListSecrets", IncludePlannedDeletion=True)
    assert sorted(s["Name"] for s in with_planned["SecretList"]) == ["keep", "planned"]


async def test_delete_uses_a_window_or_none_and_cannot_be_repeated(sm: Aws) -> None:
    await make(sm, "window")
    planned = await call(sm, "DeleteSecret", SecretId="window")
    assert planned["DeletionDate"] > datetime.now(UTC).timestamp() + 29 * 86400
    assert await fails(sm, "DeleteSecret", SecretId="window") == "InvalidRequestException"
    await make(sm, "short")
    short = await call(sm, "DeleteSecret", SecretId="short", RecoveryWindowInDays=7)
    assert short["DeletionDate"] < datetime.now(UTC).timestamp() + 8 * 86400
    await make(sm, "both")
    both = {"RecoveryWindowInDays": 7, "ForceDeleteWithoutRecovery": True}
    assert await fails(sm, "DeleteSecret", SecretId="both", **both) == "InvalidParameterException"
    assert await fails(sm, "DeleteSecret", SecretId="both", RecoveryWindowInDays=6) == (
        "ValidationException"
    )
    forced = await call(sm, "DeleteSecret", SecretId="both", ForceDeleteWithoutRecovery=True)
    assert forced["DeletionDate"] <= datetime.now(UTC).timestamp() + 5


async def test_restore_brings_a_planned_deletion_back(sm: Aws) -> None:
    await make(sm, "back")
    await call(sm, "RestoreSecret", SecretId="back")
    await call(sm, "DeleteSecret", SecretId="back")
    restored = await call(sm, "RestoreSecret", SecretId="back")
    assert restored["Name"] == "back"
    assert "DeletedDate" not in await call(sm, "DescribeSecret", SecretId="back")
    assert (await call(sm, "GetSecretValue", SecretId="back"))["SecretString"] == "one"


async def test_a_secret_scheduled_for_deletion_takes_no_change_or_read(sm: Aws) -> None:
    made = await make(sm, "parked")
    await call(sm, "DeleteSecret", SecretId="parked")
    code = "InvalidRequestException"
    assert await fails(sm, "GetSecretValue", SecretId="parked") == code
    assert await fails(sm, "PutSecretValue", SecretId="parked", SecretString="x") == code
    assert await fails(sm, "UpdateSecret", SecretId="parked", Description="d") == code
    assert await fails(sm, "TagResource", SecretId="parked", Tags=[{"Key": "a"}]) == code
    assert await fails(sm, "UntagResource", SecretId="parked", TagKeys=["a"]) == code
    assert await fails(sm, "ListSecretVersionIds", SecretId="parked") == code
    stage = {"VersionStage": "AWSCURRENT", "MoveToVersionId": made["VersionId"]}
    assert await fails(sm, "UpdateSecretVersionStage", SecretId="parked", **stage) == code
    batch = await call(sm, "BatchGetSecretValue", SecretIdList=["parked"])
    assert batch["SecretValues"] == []
    assert batch["Errors"][0]["ErrorCode"] == code


async def test_a_removed_secret_is_not_found_anywhere(sm: Aws, cloud: FastAPI) -> None:
    await make(sm, "removed")
    await call(sm, "DeleteSecret", SecretId="removed", ForceDeleteWithoutRecovery=True)
    assert await fails(sm, "DescribeSecret", SecretId="removed") == "ResourceNotFoundException"
    await edit(cloud, "removed", purge_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await fails(sm, "RestoreSecret", SecretId="removed") == "ResourceNotFoundException"
    listed = await call(sm, "ListSecrets", IncludePlannedDeletion=True)
    assert listed["SecretList"] == []


# Values and labels.


async def test_a_get_reads_the_current_previous_or_named_version(sm: Aws) -> None:
    first = await make(sm, "labels", "one")
    second = await call(sm, "PutSecretValue", SecretId="labels", SecretString="two")
    current = await call(sm, "GetSecretValue", SecretId="labels")
    assert current["SecretString"] == "two"
    assert current["VersionStages"] == ["AWSCURRENT"]
    previous = await call(sm, "GetSecretValue", SecretId="labels", VersionStage="AWSPREVIOUS")
    assert previous["VersionId"] == first["VersionId"]
    assert previous["SecretString"] == "one"
    by_id = await call(sm, "GetSecretValue", SecretId="labels", VersionId=second["VersionId"])
    assert by_id["SecretString"] == "two"
    both = {"VersionId": first["VersionId"], "VersionStage": "AWSCURRENT"}
    assert await fails(sm, "GetSecretValue", SecretId="labels", **both) == (
        "InvalidRequestException"
    )
    missing_id = "0" * 36
    assert await fails(sm, "GetSecretValue", SecretId="labels", VersionId=missing_id) == (
        "ResourceNotFoundException"
    )
    assert await fails(sm, "GetSecretValue", SecretId="labels", VersionStage="AWSPENDING") == (
        "ResourceNotFoundException"
    )


async def test_a_version_id_with_a_stage_it_does_not_have_is_refused(sm: Aws) -> None:
    first = await make(sm, "stage")
    await call(sm, "PutSecretValue", SecretId="stage", SecretString="two")
    wrong = {"VersionId": first["VersionId"], "VersionStage": "AWSCURRENT"}
    assert await fails(sm, "GetSecretValue", SecretId="stage", **wrong) == "InvalidRequestException"
    right = {"VersionId": first["VersionId"], "VersionStage": "AWSPREVIOUS"}
    assert (await call(sm, "GetSecretValue", SecretId="stage", **right))["SecretString"] == "one"


async def test_a_put_moves_the_current_label_and_keeps_the_others(sm: Aws) -> None:
    await make(sm, "moves", "one")
    await call(
        sm, "PutSecretValue", SecretId="moves", SecretString="two", VersionStages=["AWSPENDING"]
    )
    current = await call(sm, "GetSecretValue", SecretId="moves")
    assert current["SecretString"] == "one"
    await call(sm, "PutSecretValue", SecretId="moves", SecretString="three")
    assert (await call(sm, "GetSecretValue", SecretId="moves"))["SecretString"] == "three"
    assert (await call(sm, "GetSecretValue", SecretId="moves", VersionStage="AWSPREVIOUS"))[
        "SecretString"
    ] == "one"


async def test_a_put_that_moves_a_label_takes_it_from_the_version_that_had_it(sm: Aws) -> None:
    await make(sm, "takes", "one")
    second = await call(
        sm, "PutSecretValue", SecretId="takes", SecretString="two", VersionStages=["X"]
    )
    await call(sm, "PutSecretValue", SecretId="takes", SecretString="three", VersionStages=["X"])
    on_x = await call(sm, "GetSecretValue", SecretId="takes", VersionStage="X")
    assert on_x["SecretString"] == "three"
    assert second["VersionId"] != on_x["VersionId"]


async def test_a_put_needs_one_value_and_refuses_a_rotation_token(sm: Aws) -> None:
    await make(sm, "needs")
    assert await fails(sm, "PutSecretValue", SecretId="needs") == "InvalidRequestException"
    both = {"SecretString": "a", "SecretBinary": "YQ=="}
    assert await fails(sm, "PutSecretValue", SecretId="needs", **both) == "InvalidRequestException"
    rotation = {"SecretString": "a", "RotationToken": "r" * 36}
    assert await fails(sm, "PutSecretValue", SecretId="needs", **rotation) == (
        "InvalidRequestException"
    )
    empty_stages = {"SecretString": "a", "VersionStages": []}
    assert await fails(sm, "PutSecretValue", SecretId="needs", **empty_stages) == (
        "ValidationException"
    )


async def test_a_put_retry_with_the_same_token_returns_the_same_version(sm: Aws) -> None:
    await make(sm, "retry", "one")
    token = "r" * 32
    first = await call(
        sm, "PutSecretValue", SecretId="retry", SecretString="two", ClientRequestToken=token
    )
    again = await call(
        sm, "PutSecretValue", SecretId="retry", SecretString="two", ClientRequestToken=token
    )
    assert first["VersionId"] == again["VersionId"] == token
    assert (
        await fails(
            sm, "PutSecretValue", SecretId="retry", SecretString="other", ClientRequestToken=token
        )
        == "ResourceExistsException"
    )


async def test_a_retry_is_not_the_same_when_the_old_version_lost_its_value(
    sm: Aws, cloud: FastAPI
) -> None:
    await make(sm, "lost", "one")
    token = "l" * 32
    await call(sm, "PutSecretValue", SecretId="lost", SecretString="two", ClientRequestToken=token)
    await edit_version(cloud, token, value=None)
    code = await fails(
        sm, "PutSecretValue", SecretId="lost", SecretString="two", ClientRequestToken=token
    )
    assert code == "ResourceExistsException"


async def test_a_value_with_no_bytes_left_is_not_found(sm: Aws, cloud: FastAPI) -> None:
    made = await make(sm, "gone-value")
    await edit_version(cloud, made["VersionId"], value=None)
    assert await fails(sm, "GetSecretValue", SecretId="gone-value") == "ResourceNotFoundException"


async def test_update_changes_the_text_and_adds_a_value(sm: Aws) -> None:
    await make(sm, "upd", "one", Description="old", Type="t")
    changed = await call(sm, "UpdateSecret", SecretId="upd", Description="new", Type="u")
    assert "VersionId" not in changed
    described = await call(sm, "DescribeSecret", SecretId="upd")
    assert (described["Description"], described["Type"]) == ("new", "u")
    cleared = await call(sm, "UpdateSecret", SecretId="upd", Description="", Type="")
    assert cleared["Name"] == "upd"
    after = await call(sm, "DescribeSecret", SecretId="upd")
    assert "Description" not in after
    assert "Type" not in after
    with_value = await call(sm, "UpdateSecret", SecretId="upd", SecretString="two")
    assert with_value["VersionId"]
    assert (await call(sm, "GetSecretValue", SecretId="upd"))["SecretString"] == "two"


async def test_update_takes_a_token_without_a_value_and_refuses_customer_keys(sm: Aws) -> None:
    await make(sm, "upd2")
    token = {"ClientRequestToken": "u" * 32}
    # Amazon's client fills in a token by itself, also when only the description changes.
    kept = await call(sm, "UpdateSecret", SecretId="upd2", Description="d", **token)
    assert "VersionId" not in kept
    assert await fails(sm, "UpdateSecret", SecretId="upd2", KmsKeyId="k") == (
        "InvalidRequestException"
    )
    await call(sm, "UpdateSecret", SecretId="upd2", Description="same", SecretString="x")
    await call(sm, "UpdateSecret", SecretId="upd2", SecretString="y", ClientRequestToken="v" * 32)


async def test_update_with_a_token_and_a_value_is_a_retry_when_it_matches(sm: Aws) -> None:
    await make(sm, "upd3")
    token = "w" * 32
    first = await call(
        sm, "UpdateSecret", SecretId="upd3", SecretString="x", ClientRequestToken=token
    )
    again = await call(
        sm, "UpdateSecret", SecretId="upd3", SecretString="x", ClientRequestToken=token
    )
    assert first["VersionId"] == again["VersionId"] == token


async def test_a_stage_can_be_moved_removed_and_refused(sm: Aws) -> None:
    first = await make(sm, "stg", "one")
    second = await call(sm, "PutSecretValue", SecretId="stg", SecretString="two")
    assert (
        await fails(sm, "UpdateSecretVersionStage", SecretId="stg", VersionStage="AWSCURRENT")
        == "InvalidParameterException"
    )
    await call(
        sm,
        "UpdateSecretVersionStage",
        SecretId="stg",
        VersionStage="MINE",
        MoveToVersionId=first["VersionId"],
    )
    mine = await call(sm, "GetSecretValue", SecretId="stg", VersionStage="MINE")
    assert mine["VersionId"] == first["VersionId"]
    assert (
        await fails(
            sm,
            "UpdateSecretVersionStage",
            SecretId="stg",
            VersionStage="MINE",
            MoveToVersionId=second["VersionId"],
        )
        == "InvalidParameterException"
    )
    await call(
        sm,
        "UpdateSecretVersionStage",
        SecretId="stg",
        VersionStage="MINE",
        RemoveFromVersionId=first["VersionId"],
    )
    moved = {
        "SecretId": "stg",
        "VersionStage": "AWSPREVIOUS",
        "RemoveFromVersionId": first["VersionId"],
        "MoveToVersionId": second["VersionId"],
    }
    await call(sm, "UpdateSecretVersionStage", **moved)
    previous = await call(sm, "GetSecretValue", SecretId="stg", VersionStage="AWSPREVIOUS")
    assert previous["VersionId"] == second["VersionId"]
    assert (
        await fails(sm, "GetSecretValue", SecretId="stg", VersionStage="MINE")
        == "ResourceNotFoundException"
    )
    again = {"SecretId": "stg", "VersionStage": "MINE", "RemoveFromVersionId": first["VersionId"]}
    assert await fails(sm, "UpdateSecretVersionStage", **again) == "InvalidParameterException"
    missing = {"SecretId": "stg", "VersionStage": "MINE", "MoveToVersionId": "0" * 36}
    assert await fails(sm, "UpdateSecretVersionStage", **missing) == "ResourceNotFoundException"
    gone = {"SecretId": "stg", "VersionStage": "MINE", "RemoveFromVersionId": "0" * 36}
    assert await fails(sm, "UpdateSecretVersionStage", **gone) == "ResourceNotFoundException"


async def test_a_stage_already_on_its_version_is_left_as_it_is(sm: Aws) -> None:
    made = await make(sm, "same")
    again = {"SecretId": "same", "VersionStage": "AWSCURRENT", "MoveToVersionId": made["VersionId"]}
    assert await call(sm, "UpdateSecretVersionStage", **again) == {
        "ARN": made["ARN"],
        "Name": "same",
    }


async def test_the_list_of_versions_hides_deprecated_ones_unless_asked(sm: Aws) -> None:
    first = await make(sm, "vers", "one")
    await call(sm, "PutSecretValue", SecretId="vers", SecretString="two")
    await call(
        sm,
        "UpdateSecretVersionStage",
        SecretId="vers",
        VersionStage="AWSPREVIOUS",
        RemoveFromVersionId=first["VersionId"],
    )
    shown = await call(sm, "ListSecretVersionIds", SecretId="vers")
    assert len(shown["Versions"]) == 1
    everything = await call(sm, "ListSecretVersionIds", SecretId="vers", IncludeDeprecated=True)
    assert len(everything["Versions"]) == 2
    deprecated = [v for v in everything["Versions"] if "VersionStages" not in v]
    assert deprecated[0]["VersionId"] == first["VersionId"]


async def test_the_version_list_pages_with_a_token(sm: Aws) -> None:
    await make(sm, "paged", "one")
    for text in ("two", "three"):
        await call(sm, "PutSecretValue", SecretId="paged", SecretString=text)
    page = await call(
        sm, "ListSecretVersionIds", SecretId="paged", MaxResults=2, IncludeDeprecated=True
    )
    assert len(page["Versions"]) == 2
    rest = await call(
        sm,
        "ListSecretVersionIds",
        SecretId="paged",
        MaxResults=2,
        IncludeDeprecated=True,
        NextToken=page["NextToken"],
    )
    assert len(rest["Versions"]) == 1
    assert "NextToken" not in rest
    assert (
        await fails(sm, "ListSecretVersionIds", SecretId="paged", NextToken="bad")
        == "InvalidNextTokenException"
    )


async def test_deprecated_versions_past_the_limit_and_a_day_are_gone(
    sm: Aws, cloud: FastAPI
) -> None:
    await make(sm, "old", "one")
    await add_old_versions(cloud, "old", 101, 2)
    listed = await call(
        sm, "ListSecretVersionIds", SecretId="old", IncludeDeprecated=True, MaxResults=100
    )
    total = len(listed["Versions"]) + len(
        (
            await call(
                sm,
                "ListSecretVersionIds",
                SecretId="old",
                IncludeDeprecated=True,
                MaxResults=100,
                NextToken=listed["NextToken"],
            )
        )["Versions"]
    )
    assert total == 101
    await call(sm, "PutSecretValue", SecretId="old", SecretString="two")
    assert await count_versions(cloud, "old") == 101


async def test_the_batch_read_gives_values_and_errors_for_a_list_of_names(sm: Aws) -> None:
    await make(sm, "b1", "one")
    await make(sm, "b2", "two")
    got = await call(sm, "BatchGetSecretValue", SecretIdList=["b1", "b2", "missing"])
    assert sorted(v["SecretString"] for v in got["SecretValues"]) == ["one", "two"]
    assert got["Errors"] == [
        {
            "SecretId": "missing",
            "ErrorCode": "ResourceNotFoundException",
            "Message": "Secrets Manager can't find the specified secret.",
        }
    ]
    no_value = await call(sm, "CreateSecret", Name="b3")
    assert no_value["Name"] == "b3"
    empty = await call(sm, "BatchGetSecretValue", SecretIdList=["b3"])
    assert empty["Errors"][0]["ErrorCode"] == "ResourceNotFoundException"


async def test_the_batch_read_takes_filters_or_names_but_not_both(sm: Aws, app_sm: Aws) -> None:
    await make(sm, "app-one")
    await make(sm, "two")
    both = {"SecretIdList": ["two"], "Filters": [{"Key": "name", "Values": ["app"]}]}
    assert await fails(sm, "BatchGetSecretValue", **both) == "InvalidParameterException"
    assert await fails(sm, "BatchGetSecretValue") == "InvalidParameterException"
    paging = {"SecretIdList": ["two"], "MaxResults": 2}
    assert await fails(sm, "BatchGetSecretValue", **paging) == "InvalidParameterException"
    by_filter = await call(
        app_sm, "BatchGetSecretValue", Filters=[{"Key": "name", "Values": ["app"]}]
    )
    assert [v["Name"] for v in by_filter["SecretValues"]] == ["app-one"]
    assert by_filter["Errors"] == []


async def test_the_batch_filter_pages_and_reports_a_secret_without_a_value(sm: Aws) -> None:
    for name in ("p1", "p2", "p3"):
        await make(sm, name)
    await call(sm, "CreateSecret", Name="p0")
    first = await call(
        sm, "BatchGetSecretValue", Filters=[{"Key": "name", "Values": ["p"]}], MaxResults=2
    )
    assert [v["Name"] for v in first["SecretValues"]] == ["p1"]
    assert [e["SecretId"] for e in first["Errors"]] == ["p0"]
    assert first["Errors"][0]["ErrorCode"] == "ResourceNotFoundException"
    rest = await call(
        sm,
        "BatchGetSecretValue",
        Filters=[{"Key": "name", "Values": ["p"]}],
        NextToken=first["NextToken"],
    )
    assert sorted(v["Name"] for v in rest["SecretValues"]) == ["p2", "p3"]
    assert rest["Errors"] == []
    assert "NextToken" not in rest
    assert (
        await fails(sm, "BatchGetSecretValue", Filters=[], NextToken="nope")
        == "InvalidNextTokenException"
    )


async def test_a_tag_is_merged_and_a_tag_can_be_removed(sm: Aws) -> None:
    await make(sm, "tags", Tags=[{"Key": "a", "Value": "1"}])
    await call(
        sm,
        "TagResource",
        SecretId="tags",
        Tags=[{"Key": "a", "Value": "2"}, {"Key": "b", "Value": "3"}],
    )
    tags = (await call(sm, "DescribeSecret", SecretId="tags"))["Tags"]
    assert tags == [{"Key": "a", "Value": "2"}, {"Key": "b", "Value": "3"}]
    assert await call(sm, "UntagResource", SecretId="tags", TagKeys=["a", "never"]) == {}
    assert (await call(sm, "DescribeSecret", SecretId="tags"))["Tags"] == [
        {"Key": "b", "Value": "3"}
    ]
    assert await fails(sm, "TagResource", SecretId="tags") == "ValidationException"
    assert await fails(sm, "UntagResource", SecretId="tags") == "ValidationException"


async def test_a_batch_of_names_is_limited_and_takes_no_paging(sm: Aws) -> None:
    await make(sm, "one")
    assert await fails(sm, "BatchGetSecretValue", SecretIdList=["one"], NextToken="x") == (
        "InvalidParameterException"
    )
    assert await fails(sm, "BatchGetSecretValue", SecretIdList=[]) == "ValidationException"
    too_many = ["x"] * 21
    assert await fails(sm, "BatchGetSecretValue", SecretIdList=too_many) == "ValidationException"


async def test_a_bad_secret_id_is_refused(sm: Aws) -> None:
    assert await fails(sm, "DescribeSecret", SecretId="") == "ValidationException"
    assert await fails(sm, "DescribeSecret", SecretId=5) == "ValidationException"
    assert await fails(sm, "DescribeSecret") == "ValidationException"


# Random passwords.


async def test_a_random_password_has_the_length_and_the_types_asked_for(sm: Aws) -> None:
    default = await call(sm, "GetRandomPassword")
    assert len(default["RandomPassword"]) == 32
    short = await call(sm, "GetRandomPassword", PasswordLength=4)
    assert len(short["RandomPassword"]) == 4
    digits = await call(
        sm,
        "GetRandomPassword",
        PasswordLength=40,
        ExcludeLowercase=True,
        ExcludeUppercase=True,
        ExcludePunctuation=True,
    )
    assert set(digits["RandomPassword"]) <= set("0123456789")
    letters = await call(
        sm, "GetRandomPassword", PasswordLength=40, ExcludeNumbers=True, ExcludePunctuation=True
    )
    assert set(letters["RandomPassword"]) <= set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    )
    spaced = await call(
        sm,
        "GetRandomPassword",
        PasswordLength=200,
        ExcludeLowercase=True,
        ExcludeUppercase=True,
        ExcludeNumbers=True,
        ExcludePunctuation=True,
        IncludeSpace=True,
        RequireEachIncludedType=False,
    )
    assert set(spaced["RandomPassword"]) <= {" "}
    excluded = await call(sm, "GetRandomPassword", PasswordLength=60, ExcludeCharacters="abc")
    assert not set(excluded["RandomPassword"]) & set("abc")
    loose = await call(sm, "GetRandomPassword", PasswordLength=3, RequireEachIncludedType=False)
    assert len(loose["RandomPassword"]) == 3


async def test_a_random_password_that_cannot_be_made_is_refused(sm: Aws) -> None:
    nothing = {
        "ExcludeLowercase": True,
        "ExcludeUppercase": True,
        "ExcludeNumbers": True,
        "ExcludePunctuation": True,
    }
    assert await fails(sm, "GetRandomPassword", **nothing) == "InvalidParameterException"
    assert await fails(sm, "GetRandomPassword", PasswordLength=2) == "InvalidParameterException"
    assert await fails(sm, "GetRandomPassword", PasswordLength=0) == "ValidationException"
    assert (
        await fails(sm, "GetRandomPassword", RequireEachIncludedType="yes") == "ValidationException"
    )


async def test_a_list_of_names_holds_only_strings_without_nul(sm: Aws) -> None:
    await make(sm, "items")
    assert await fails(sm, "BatchGetSecretValue", SecretIdList=[1]) == "ValidationException"
    nul = ["items\x00"]
    assert await fails(sm, "BatchGetSecretValue", SecretIdList=nul) == "InvalidParameterException"
    stage = {"SecretId": "items", "VersionStage": "AWSCURRENT", "MoveToVersionId": "0" * 32}
    assert await fails(sm, "UpdateSecretVersionStage", **stage) == "ResourceNotFoundException"
    assert await fails(sm, "ListSecrets", Filters=[{"Key": "name", "Values": [2]}]) == (
        "ValidationException"
    )

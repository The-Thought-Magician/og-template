"""DynamoDB backups and point-in-time restores, through the server's own routes: a backup copies a
table, a restore writes a new table, and a point-in-time restore rebuilds the table as it was at
a chosen time from the history of its changes."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings

from .amazon_dynamo_support import call, create, set_pitr_start
from .conftest import SECRET, Aws


@pytest.fixture
def dynamo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DYNAMO_ENABLED", "true")
    dynamo_settings.cache_clear()
    yield
    dynamo_settings.cache_clear()


@pytest.fixture
async def dyn(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "dyn-key", "dyn-key-secret", table_prefix="dyn-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "dyn-key", "dyn-key-secret")


@pytest.fixture
async def other(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    """A key that may use only the tables named other-*."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "other-key", "other-key-secret", table_prefix="other-"
        )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "other-key", "other-key-secret")


async def put(aws: Aws, table: str, item_id: str, value: str) -> None:
    response = await call(
        aws, "PutItem", TableName=table, Item={"id": {"S": item_id}, "v": {"S": value}}
    )
    assert response.status_code == 200, response.text


async def read(aws: Aws, table: str, item_id: str) -> dict[str, Any] | None:
    response = await call(aws, "GetItem", TableName=table, Key={"id": {"S": item_id}})
    assert response.status_code == 200, response.text
    return response.json().get("Item")


async def backup(aws: Aws, table: str, name: str) -> str:
    response = await call(aws, "CreateBackup", TableName=table, BackupName=name)
    assert response.status_code == 200, response.text
    return response.json()["BackupDetails"]["BackupArn"]


async def enable_pitr(aws: Aws, table: str, days: int = 7) -> None:
    response = await call(
        aws,
        "UpdateContinuousBackups",
        TableName=table,
        PointInTimeRecoverySpecification={
            "PointInTimeRecoveryEnabled": True,
            "RecoveryPeriodInDays": days,
        },
    )
    assert response.status_code == 200, response.text


async def test_backup_describe_list_and_delete(dyn: Aws) -> None:
    await create(dyn, "dyn-books")
    await put(dyn, "dyn-books", "a", "one")
    arn = await backup(dyn, "dyn-books", "books-1")

    described = await call(dyn, "DescribeBackup", BackupArn=arn)
    assert described.status_code == 200, described.text
    source = described.json()["BackupDescription"]["SourceTableDetails"]
    assert source["TableName"] == "dyn-books"
    assert source["ItemCount"] == 1
    assert source["BillingMode"] == "PAY_PER_REQUEST"

    listed = await call(dyn, "ListBackups", TableName="dyn-books")
    assert [b["BackupArn"] for b in listed.json()["BackupSummaries"]] == [arn]

    deleted = await call(dyn, "DeleteBackup", BackupArn=arn)
    assert deleted.json()["BackupDescription"]["BackupDetails"]["BackupStatus"] == "DELETED"
    gone = await call(dyn, "DescribeBackup", BackupArn=arn)
    assert gone.status_code == 400
    assert gone.json()["__type"].endswith("BackupNotFoundException")


async def test_list_backups_pages_and_filters(dyn: Aws) -> None:
    await create(dyn, "dyn-pages")
    first = await backup(dyn, "dyn-pages", "pages-1")
    second = await backup(dyn, "dyn-pages", "pages-2")

    page = await call(dyn, "ListBackups", Limit=1)
    body = page.json()
    assert [b["BackupArn"] for b in body["BackupSummaries"]] == [first]
    assert body["LastEvaluatedBackupArn"] == first

    rest = await call(dyn, "ListBackups", ExclusiveStartBackupArn=first, Limit=5)
    assert [b["BackupArn"] for b in rest.json()["BackupSummaries"]] == [second]

    assert (await call(dyn, "ListBackups", BackupType="SYSTEM")).json() == {"BackupSummaries": []}
    assert (await call(dyn, "ListBackups", BackupType="AWS_BACKUP")).json() == {
        "BackupSummaries": []
    }
    everything = await call(dyn, "ListBackups", BackupType="ALL", TableName="dyn-pages")
    assert len(everything.json()["BackupSummaries"]) == 2


@pytest.mark.parametrize(
    "params",
    [
        {"Limit": 0},
        {"Limit": 101},
        {"Limit": True},
        {"BackupType": "MINE"},
        {"ExclusiveStartBackupArn": "arn:aws:dynamodb:us-east-1:123456789012:table/x/backup/nope"},
    ],
)
async def test_list_backups_refuses_bad_parameters(dyn: Aws, params: dict[str, Any]) -> None:
    response = await call(dyn, "ListBackups", **params)
    assert response.status_code == 400, response.text


async def test_a_key_without_a_prefix_lists_no_backups(cloud: FastAPI, dynamo_on: None) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "bare-key", "bare-key-secret")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        bare = Aws(http, "bare-key", "bare-key-secret")
        response = await call(bare, "ListBackups")
    assert response.json() == {"BackupSummaries": []}


async def test_backups_of_another_prefix_are_not_found(dyn: Aws, other: Aws) -> None:
    await create(other, "other-ledger")
    arn = await backup(other, "other-ledger", "ledger-1")
    for operation in ("DescribeBackup", "DeleteBackup"):
        response = await call(dyn, operation, BackupArn=arn)
        assert response.status_code == 400
        assert response.json()["__type"].endswith("BackupNotFoundException")
    listed = await call(dyn, "ListBackups", ExclusiveStartBackupArn=arn)
    assert listed.status_code == 400


async def test_backup_of_a_missing_table_is_refused(dyn: Aws) -> None:
    response = await call(dyn, "CreateBackup", TableName="dyn-none", BackupName="none-1")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ResourceNotFoundException")


async def test_backup_refuses_a_table_past_the_item_limit(
    dyn: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create(dyn, "dyn-many")
    await put(dyn, "dyn-many", "a", "1")
    await put(dyn, "dyn-many", "b", "2")
    monkeypatch.setenv("DYNAMO_FILE_MAX_ITEMS", "1")
    dynamo_settings.cache_clear()
    try:
        response = await call(dyn, "CreateBackup", TableName="dyn-many", BackupName="many-1")
    finally:
        dynamo_settings.cache_clear()
    assert response.status_code == 400
    assert response.json()["__type"].endswith("LimitExceededException")


async def test_restore_from_backup_copies_items_and_keeps_the_key(dyn: Aws) -> None:
    await create(dyn, "dyn-source")
    await put(dyn, "dyn-source", "a", "kept")
    arn = await backup(dyn, "dyn-source", "source-1")
    await put(dyn, "dyn-source", "b", "after the backup")

    restored = await call(
        dyn, "RestoreTableFromBackup", BackupArn=arn, TargetTableName="dyn-restored"
    )
    assert restored.status_code == 200, restored.text
    description = restored.json()["TableDescription"]
    assert description["TableName"] == "dyn-restored"
    assert description["KeySchema"] == [{"AttributeName": "id", "KeyType": "HASH"}]
    assert await read(dyn, "dyn-restored", "a") == {"id": {"S": "a"}, "v": {"S": "kept"}}
    assert await read(dyn, "dyn-restored", "b") is None


async def test_restore_from_backup_applies_the_billing_overrides(dyn: Aws) -> None:
    await create(dyn, "dyn-billed")
    arn = await backup(dyn, "dyn-billed", "billed-1")
    restored = await call(
        dyn,
        "RestoreTableFromBackup",
        BackupArn=arn,
        TargetTableName="dyn-billed-2",
        BillingModeOverride="PROVISIONED",
        ProvisionedThroughputOverride={"ReadCapacityUnits": 3, "WriteCapacityUnits": 2},
    )
    assert restored.status_code == 200, restored.text
    table = restored.json()["TableDescription"]
    assert "BillingModeSummary" not in table
    assert table["ProvisionedThroughput"]["ReadCapacityUnits"] == 3
    assert table["ProvisionedThroughput"]["WriteCapacityUnits"] == 2


async def test_restore_from_backup_defaults_missing_capacity_to_one(dyn: Aws) -> None:
    await create(dyn, "dyn-defaults")
    arn = await backup(dyn, "dyn-defaults", "defaults-1")
    restored = await call(
        dyn,
        "RestoreTableFromBackup",
        BackupArn=arn,
        TargetTableName="dyn-defaults-2",
        BillingModeOverride="PROVISIONED",
        ProvisionedThroughputOverride={},
    )
    assert restored.status_code == 200, restored.text
    throughput = restored.json()["TableDescription"]["ProvisionedThroughput"]
    assert throughput["ReadCapacityUnits"] == 1
    assert throughput["WriteCapacityUnits"] == 1


@pytest.mark.parametrize(
    "params",
    [
        {"GlobalSecondaryIndexOverride": [{"IndexName": "x"}]},
        {"LocalSecondaryIndexOverride": [{"IndexName": "x"}]},
        {"OnDemandThroughputOverride": {"MaxReadRequestUnits": 1}},
        {"SSESpecificationOverride": {"Enabled": True}},
        {"BillingModeOverride": "MAYBE"},
        {"ProvisionedThroughputOverride": {"ReadCapacityUnits": 0}},
        {"ProvisionedThroughputOverride": {"WriteCapacityUnits": True}},
    ],
)
async def test_restore_overrides_that_are_not_allowed_are_refused(
    dyn: Aws, params: dict[str, Any]
) -> None:
    await create(dyn, "dyn-overrides")
    arn = await backup(dyn, "dyn-overrides", "overrides-1")
    response = await call(
        dyn,
        "RestoreTableFromBackup",
        BackupArn=arn,
        TargetTableName="dyn-overrides-2",
        **params,
    )
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


async def test_restore_into_an_existing_table_is_refused(dyn: Aws) -> None:
    await create(dyn, "dyn-taken")
    arn = await backup(dyn, "dyn-taken", "taken-1")
    response = await call(dyn, "RestoreTableFromBackup", BackupArn=arn, TargetTableName="dyn-taken")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("TableAlreadyExistsException")


async def test_restore_into_another_prefix_is_denied(dyn: Aws) -> None:
    await create(dyn, "dyn-mine")
    arn = await backup(dyn, "dyn-mine", "mine-1")
    response = await call(
        dyn, "RestoreTableFromBackup", BackupArn=arn, TargetTableName="other-stolen"
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("AccessDeniedException")


async def test_restore_with_a_bad_target_name_is_refused(dyn: Aws) -> None:
    await create(dyn, "dyn-names")
    arn = await backup(dyn, "dyn-names", "names-1")
    response = await call(dyn, "RestoreTableFromBackup", BackupArn=arn, TargetTableName="no spaces")
    assert response.status_code == 400


async def test_restore_keeps_the_index_of_the_source(dyn: Aws) -> None:
    made = await call(
        dyn,
        "CreateTable",
        TableName="dyn-indexed",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "color", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
        GlobalSecondaryIndexes=[
            {
                "IndexName": "by-color",
                "KeySchema": [{"AttributeName": "color", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    assert made.status_code == 200, made.text
    await call(
        dyn, "PutItem", TableName="dyn-indexed", Item={"id": {"S": "a"}, "color": {"S": "red"}}
    )
    arn = await backup(dyn, "dyn-indexed", "indexed-1")
    restored = await call(
        dyn, "RestoreTableFromBackup", BackupArn=arn, TargetTableName="dyn-indexed-2"
    )
    assert restored.status_code == 200, restored.text
    found = await call(
        dyn,
        "Query",
        TableName="dyn-indexed-2",
        IndexName="by-color",
        KeyConditionExpression="color = :c",
        ExpressionAttributeValues={":c": {"S": "red"}},
    )
    assert found.status_code == 200, found.text
    assert found.json()["Count"] == 1


async def test_point_in_time_restore_needs_the_feature_on(dyn: Aws) -> None:
    await create(dyn, "dyn-plain")
    response = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableName="dyn-plain",
        TargetTableName="dyn-plain-2",
        UseLatestRestorableTime=True,
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("PointInTimeRecoveryUnavailableException")


async def test_point_in_time_restore_checks_its_parameters(dyn: Aws) -> None:
    await create(dyn, "dyn-pitr")
    await enable_pitr(dyn, "dyn-pitr")
    no_source = await call(dyn, "RestoreTableToPointInTime", TargetTableName="dyn-pitr-2")
    assert no_source.status_code == 400
    no_time = await call(
        dyn, "RestoreTableToPointInTime", SourceTableName="dyn-pitr", TargetTableName="dyn-pitr-2"
    )
    assert no_time.status_code == 400
    text_time = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableName="dyn-pitr",
        TargetTableName="dyn-pitr-2",
        RestoreDateTime="yesterday",
    )
    assert text_time.status_code == 400


async def test_point_in_time_restore_outside_the_window_is_refused(
    cloud: FastAPI, dyn: Aws
) -> None:
    await create(dyn, "dyn-window")
    await enable_pitr(dyn, "dyn-window")
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, "dyn-window", datetime.now(UTC) - timedelta(hours=2))
    too_new = (datetime.now(UTC) - timedelta(minutes=1)).timestamp()
    too_old = (datetime.now(UTC) - timedelta(days=3)).timestamp()
    for when in (too_new, too_old):
        response = await call(
            dyn,
            "RestoreTableToPointInTime",
            SourceTableName="dyn-window",
            TargetTableName="dyn-window-2",
            RestoreDateTime=when,
        )
        assert response.status_code == 400
        assert response.json()["__type"].endswith("InvalidRestoreTimeException")


async def test_point_in_time_restore_rebuilds_the_table_as_it_was(cloud: FastAPI, dyn: Aws) -> None:
    await create(dyn, "dyn-history")
    await put(dyn, "dyn-history", "kept", "v1")
    await put(dyn, "dyn-history", "changed", "v1")
    await put(dyn, "dyn-history", "removed", "v1")
    await enable_pitr(dyn, "dyn-history")
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, "dyn-history", datetime.now(UTC) - timedelta(hours=2))
    between = (datetime.now(UTC) - timedelta(minutes=30)).timestamp()
    await put(dyn, "dyn-history", "changed", "v2")
    await put(dyn, "dyn-history", "created", "v2")
    await call(dyn, "DeleteItem", TableName="dyn-history", Key={"id": {"S": "removed"}})

    restored = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableName="dyn-history",
        TargetTableName="dyn-history-then",
        RestoreDateTime=between,
    )
    assert restored.status_code == 200, restored.text
    assert await read(dyn, "dyn-history-then", "kept") == {"id": {"S": "kept"}, "v": {"S": "v1"}}
    assert await read(dyn, "dyn-history-then", "changed") == {
        "id": {"S": "changed"},
        "v": {"S": "v1"},
    }
    assert await read(dyn, "dyn-history-then", "removed") == {
        "id": {"S": "removed"},
        "v": {"S": "v1"},
    }
    assert await read(dyn, "dyn-history-then", "created") is None


async def test_point_in_time_restore_to_the_latest_time_copies_the_present(
    cloud: FastAPI, dyn: Aws
) -> None:
    await create(dyn, "dyn-present")
    await put(dyn, "dyn-present", "a", "now")
    await enable_pitr(dyn, "dyn-present")
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, "dyn-present", datetime.now(UTC) - timedelta(hours=1))
    restored = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableArn="arn:aws:dynamodb:us-east-1:000000000000:table/dyn-present",
        TargetTableName="dyn-present-2",
        UseLatestRestorableTime=True,
    )
    assert restored.status_code == 200, restored.text
    assert await read(dyn, "dyn-present-2", "a") == {"id": {"S": "a"}, "v": {"S": "now"}}


async def test_point_in_time_restore_with_too_many_changes_is_refused(
    cloud: FastAPI, dyn: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create(dyn, "dyn-busy")
    await put(dyn, "dyn-busy", "a", "1")
    await enable_pitr(dyn, "dyn-busy")
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, "dyn-busy", datetime.now(UTC) - timedelta(hours=2))
    await put(dyn, "dyn-busy", "a", "2")
    await put(dyn, "dyn-busy", "a", "3")
    monkeypatch.setenv("DYNAMO_FILE_MAX_ITEMS", "1")
    dynamo_settings.cache_clear()
    try:
        response = await call(
            dyn,
            "RestoreTableToPointInTime",
            SourceTableName="dyn-busy",
            TargetTableName="dyn-busy-2",
            UseLatestRestorableTime=True,
        )
    finally:
        dynamo_settings.cache_clear()
    assert response.status_code == 400
    assert response.json()["__type"].endswith("LimitExceededException")


async def test_point_in_time_restore_applies_the_overrides(cloud: FastAPI, dyn: Aws) -> None:
    await create(dyn, "dyn-shifted")
    await enable_pitr(dyn, "dyn-shifted")
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, "dyn-shifted", datetime.now(UTC) - timedelta(hours=2))
    response = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableName="dyn-shifted",
        TargetTableName="dyn-shifted-2",
        RestoreDateTime=(datetime.now(UTC) - timedelta(minutes=20)).timestamp(),
        BillingModeOverride="PROVISIONED",
        ProvisionedThroughputOverride={"ReadCapacityUnits": 2, "WriteCapacityUnits": 4},
    )
    assert response.status_code == 200, response.text
    table = response.json()["TableDescription"]
    assert "BillingModeSummary" not in table
    assert table["ProvisionedThroughput"]["WriteCapacityUnits"] == 4


async def test_point_in_time_restore_needs_a_source(dyn: Aws) -> None:
    response = await call(
        dyn,
        "RestoreTableToPointInTime",
        SourceTableName="dyn-absent",
        TargetTableName="dyn-absent-2",
        UseLatestRestorableTime=True,
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ResourceNotFoundException")

"""DynamoDB exports and imports to our own file folder, through the server's own routes.

The folder is a temporary one made by each test. Exports write gzip files in DynamoDB JSON, imports
read them back, and every refusal the calls can make is checked. No S3 and no network are used.
"""

import gzip
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.data import amazon_files as files
from app.cloud.data.settings_amazon import dynamo_settings

from .amazon_dynamo_support import set_pitr_start
from .conftest import Aws
from .test_data_amazon_calls import call, create, dyn, dynamo_on  # noqa: F401

SRC = "dyn-src"
KEYS = [{"AttributeName": "id", "KeyType": "HASH"}]
DEFS = [{"AttributeName": "id", "AttributeType": "S"}]


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The file folder is set to a temporary one for this test only."""
    monkeypatch.setenv("DYNAMO_EXPORT_DIR", str(tmp_path))
    dynamo_settings.cache_clear()
    yield tmp_path
    dynamo_settings.cache_clear()


def setting(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(f"DYNAMO_{name}", value)
    dynamo_settings.cache_clear()


async def source(dyn: Aws) -> str:
    """A table with two items; its ARN is returned."""
    made = await create(dyn, SRC)
    for item_id, name in [("u1", "Ann"), ("u2", "Bo")]:
        put = await call(
            dyn, "PutItem", TableName=SRC, Item={"id": {"S": item_id}, "name": {"S": name}}
        )
        assert put.status_code == 200, put.text
    return made["TableDescription"]["TableArn"]


async def export(dyn: Aws, arn: str, **extra: Any) -> dict:
    got = await call(
        dyn,
        "ExportTableToPointInTime",
        TableArn=arn,
        S3Bucket="exports-1",
        S3Prefix="daily",
        **extra,
    )
    assert got.status_code == 200, got.text
    return got.json()["ExportDescription"]


def export_dir(folder: Path, export_arn: str) -> Path:
    export_id = export_arn.rsplit("/", 1)[1]
    return folder / "exports-1" / "daily" / "AWSDynamoDB" / export_id


async def test_export_writes_gzip_files_and_is_described(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    desc = await export(dyn, arn)
    assert desc["ExportStatus"] == "COMPLETED"
    assert desc["ItemCount"] == 2
    data = export_dir(folder, desc["ExportArn"]) / "data" / "00000000.json.gz"
    lines = gzip.decompress(data.read_bytes()).decode().splitlines()
    assert sorted(json.loads(line)["Item"]["id"]["S"] for line in lines) == ["u1", "u2"]
    described = await call(dyn, "DescribeExport", ExportArn=desc["ExportArn"])
    assert described.json()["ExportDescription"]["ItemCount"] == 2
    listed = await call(dyn, "ListExports", TableArn=arn)
    assert [s["ExportArn"] for s in listed.json()["ExportSummaries"]] == [desc["ExportArn"]]


async def test_a_client_token_gives_the_same_export(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    first = await export(dyn, arn, ClientToken="tok-1")
    again = await export(dyn, arn, ClientToken="tok-1")
    assert first["ExportArn"] == again["ExportArn"]


async def test_import_reads_the_export_into_a_new_table(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    desc = await export(dyn, arn)
    export_id = desc["ExportArn"].rsplit("/", 1)[1]
    imported = await call(
        dyn,
        "ImportTable",
        S3BucketSource={"S3Bucket": "exports-1", "S3KeyPrefix": f"daily/AWSDynamoDB/{export_id}"},
        InputFormat="DYNAMODB_JSON",
        InputCompressionType="GZIP",
        TableCreationParameters={
            "TableName": "dyn-copy",
            "KeySchema": KEYS,
            "AttributeDefinitions": DEFS,
            "BillingMode": "PAY_PER_REQUEST",
        },
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()["ImportTableDescription"]
    assert body["ImportStatus"] == "COMPLETED"
    assert body["ImportedItemCount"] == 2
    got = await call(dyn, "GetItem", TableName="dyn-copy", Key={"id": {"S": "u1"}})
    assert got.json()["Item"]["name"] == {"S": "Ann"}
    described = await call(dyn, "DescribeImport", ImportArn=body["ImportArn"])
    assert described.json()["ImportTableDescription"]["ImportedItemCount"] == 2


async def test_import_refuses_a_key_held_twice(dyn: Aws, folder: Path) -> None:
    target = folder / "exports-2" / "p" / "data"
    target.mkdir(parents=True)
    line = json.dumps({"Item": {"id": {"S": "same"}}}) + "\n"
    with gzip.open(target / "00000000.json.gz", "wt") as out:
        out.write(line + line)
    got = await call(
        dyn,
        "ImportTable",
        S3BucketSource={"S3Bucket": "exports-2", "S3KeyPrefix": "p"},
        InputFormat="DYNAMODB_JSON",
        InputCompressionType="GZIP",
        TableCreationParameters={
            "TableName": "dyn-twice",
            "KeySchema": KEYS,
            "AttributeDefinitions": DEFS,
            "BillingMode": "PAY_PER_REQUEST",
        },
    )
    assert got.status_code == 400
    assert "twice" in got.json()["message"]


async def test_the_folder_is_refused_when_none_is_set(
    dyn: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DYNAMO_EXPORT_DIR", raising=False)
    dynamo_settings.cache_clear()
    arn = await source(dyn)
    got = await call(dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1")
    assert got.status_code == 400
    assert "file folder" in got.json()["message"]
    dynamo_settings.cache_clear()


async def test_parameters_this_server_does_not_build_are_refused(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    for extra in [
        {"ExportFormat": "ION"},
        {"S3SseAlgorithm": "AES256"},
        {"ExportType": "INCREMENTAL_EXPORT"},
    ]:
        got = await call(
            dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1", **extra
        )
        assert got.status_code == 400, extra


async def test_bucket_and_prefix_cannot_leave_the_folder(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    bad_bucket = await call(dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="../escape")
    assert bad_bucket.status_code == 400
    bad_prefix = await call(
        dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1", S3Prefix="../../escape"
    )
    assert bad_prefix.status_code == 400
    assert not (folder.parent / "escape").exists()


async def test_a_future_export_time_is_refused(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    got = await call(
        dyn,
        "ExportTableToPointInTime",
        TableArn=arn,
        S3Bucket="exports-1",
        ExportTime=time.time() + 3600,
    )
    assert got.status_code == 400


async def test_a_table_the_key_may_not_use_is_refused(dyn: Aws, folder: Path) -> None:
    got = await call(
        dyn,
        "ExportTableToPointInTime",
        TableArn="arn:aws:dynamodb:us-east-1:000000000000:table/other-x",
        S3Bucket="exports-1",
    )
    assert got.status_code == 400


async def test_too_many_items_for_one_export_are_refused(
    dyn: Aws, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arn = await source(dyn)
    setting(monkeypatch, "FILE_MAX_ITEMS", "1")
    got = await call(dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1")
    assert got.status_code == 400
    assert got.json()["__type"].endswith("#LimitExceededException")
    dynamo_settings.cache_clear()


async def test_unknown_export_and_import_are_named(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    missing = f"{arn}/export/00000000-0000-0000-0000-000000000000"
    got = await call(dyn, "DescribeExport", ExportArn=missing)
    assert got.json()["__type"].endswith("#ExportNotFoundException")
    gone = f"{arn}/import/00000000-0000-0000-0000-000000000000"
    got = await call(dyn, "DescribeImport", ImportArn=gone)
    assert got.json()["__type"].endswith("#ImportNotFoundException")


def write_import(folder: Path, bucket: str, prefix: str, lines: list[str], gz: bool = True) -> None:
    """One data file under the folder an import names, as an export would leave it."""
    target = folder / bucket / prefix / "data"
    target.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines) + "\n"
    if gz:
        with gzip.open(target / "00000000.json.gz", "wt") as out:
            out.write(text)
    else:
        (target / "00000000.json.gz").write_text(text)


def import_call(dyn: Aws, bucket: str, prefix: str, table: str, **extra: Any) -> Any:
    params: dict[str, Any] = {
        "S3BucketSource": {"S3Bucket": bucket, "S3KeyPrefix": prefix},
        "InputFormat": "DYNAMODB_JSON",
        "InputCompressionType": "GZIP",
        "TableCreationParameters": {
            "TableName": table,
            "KeySchema": KEYS,
            "AttributeDefinitions": DEFS,
            "BillingMode": "PAY_PER_REQUEST",
        },
    }
    params |= extra
    return call(dyn, "ImportTable", **params)


async def test_export_refuses_a_bucket_name_or_a_prefix_outside_the_folder(
    dyn: Aws, folder: Path
) -> None:
    arn = await source(dyn)
    bad_bucket = await call(dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="Bad_Bucket!")
    assert bad_bucket.status_code == 400
    assert "not a valid S3 bucket name" in bad_bucket.json()["message"]
    plain = await call(
        dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1", S3Prefix="../outside"
    )
    assert plain.status_code == 400
    assert "plain names" in plain.json()["message"]


async def test_a_link_inside_the_folder_cannot_lead_out_of_it(
    dyn: Aws, folder: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    arn = await source(dyn)
    outside = tmp_path_factory.mktemp("outside")
    (folder / "exports-6").symlink_to(outside, target_is_directory=True)
    response = await call(
        dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-6", S3Prefix="daily"
    )
    assert response.status_code == 400
    assert "outside the file folder" in response.json()["message"]


async def test_export_at_a_time_holds_the_items_as_they_were(
    dyn: Aws, folder: Path, cloud: FastAPI
) -> None:
    arn = await source(dyn)
    enabled = await call(
        dyn,
        "UpdateContinuousBackups",
        TableName=SRC,
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": True},
    )
    assert enabled.status_code == 200, enabled.text
    async with cloud.state.sessions.begin() as session:
        await set_pitr_start(session, SRC, datetime.now(UTC) - timedelta(hours=2))
    before = (datetime.now(UTC) - timedelta(minutes=30)).timestamp()
    await call(
        dyn,
        "PutItem",
        TableName=SRC,
        Item={"id": {"S": "u3"}, "name": {"S": "Cy"}},
    )
    await call(
        dyn,
        "PutItem",
        TableName=SRC,
        Item={"id": {"S": "u1"}, "name": {"S": "Ann changed"}},
    )
    desc = await export(dyn, arn, ExportTime=before, ClientToken="tok-time")
    assert desc["ExportTime"] == before
    assert desc["ClientToken"] == "tok-time"
    data = export_dir(folder, desc["ExportArn"]) / "data" / "00000000.json.gz"
    names = sorted(
        json.loads(line)["Item"]["name"]["S"]
        for line in gzip.decompress(data.read_bytes()).decode().splitlines()
    )
    assert names == ["Ann", "Bo"]


async def test_export_time_outside_the_history_is_refused(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    too_old = (datetime.now(UTC) - timedelta(days=60)).timestamp()
    for when in (future, too_old):
        response = await call(
            dyn,
            "ExportTableToPointInTime",
            TableArn=arn,
            S3Bucket="exports-1",
            ExportTime=when,
        )
        assert response.status_code == 400
        assert "point-in-time history" in response.json()["message"]


async def test_export_refuses_a_table_past_the_item_limit(
    dyn: Aws, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arn = await source(dyn)
    setting(monkeypatch, "FILE_MAX_ITEMS", "1")
    response = await call(dyn, "ExportTableToPointInTime", TableArn=arn, S3Bucket="exports-1")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("LimitExceededException")


async def test_listing_exports_pages_and_filters_by_table(dyn: Aws, folder: Path) -> None:
    arn = await source(dyn)
    first = await export(dyn, arn)
    second = await export(dyn, arn)
    in_order = sorted([first["ExportArn"], second["ExportArn"]])
    page = await call(dyn, "ListExports", TableArn=arn, MaxResults=1)
    body = page.json()
    assert [s["ExportArn"] for s in body["ExportSummaries"]] == in_order[:1]
    assert body["NextToken"] == in_order[0]
    rest = await call(dyn, "ListExports", TableArn=arn, NextToken=body["NextToken"])
    assert [s["ExportArn"] for s in rest.json()["ExportSummaries"]] == in_order[1:]
    everything = await call(dyn, "ListExports")
    assert len(everything.json()["ExportSummaries"]) == 2


async def test_listing_exports_of_another_prefix_is_denied(dyn: Aws, folder: Path) -> None:
    await source(dyn)
    denied = await call(
        dyn, "ListExports", TableArn="arn:aws:dynamodb:us-east-1:000000000000:table/other-x"
    )
    assert denied.status_code == 400
    assert denied.json()["__type"].endswith("AccessDeniedException")


async def test_describing_a_foreign_or_unknown_export_is_refused(dyn: Aws, folder: Path) -> None:
    not_ours = await call(
        dyn, "DescribeExport", ExportArn="arn:aws:s3:::not-a-dynamo-export-arn-at-all-here"
    )
    assert not_ours.status_code == 400
    assert "not one of this server's" in not_ours.json()["message"]
    missing = await call(
        dyn,
        "DescribeExport",
        ExportArn="arn:aws:dynamodb:us-east-1:000000000000:table/dyn-src/export/00000000-0000-4000-8000-000000000000",
    )
    assert missing.status_code == 400
    assert missing.json()["__type"].endswith("ExportNotFoundException")
    other = await call(
        dyn,
        "DescribeExport",
        ExportArn="arn:aws:dynamodb:us-east-1:000000000000:table/other-x/export/00000000-0000-4000-8000-000000000000",
    )
    assert other.json()["__type"].endswith("AccessDeniedException")


async def test_import_needs_a_folder_with_files(dyn: Aws, folder: Path) -> None:
    empty = await import_call(dyn, "exports-9", "nothing", "dyn-empty")
    assert empty.status_code == 400
    assert "No files are in the folder" in empty.json()["message"]


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"S3BucketSource": {"S3KeyPrefix": "p"}}, "S3BucketSource needs S3Bucket"),
        ({"InputFormat": "CSV"}, "Only DYNAMODB_JSON input"),
        ({"InputCompressionType": "BZIP2"}, "Only GZIP and NONE compression"),
        (
            {"TableCreationParameters": {"KeySchema": KEYS}},
            "TableCreationParameters needs TableName",
        ),
    ],
)
async def test_import_refuses_bad_parameters(
    dyn: Aws, folder: Path, params: dict[str, Any], message: str
) -> None:
    write_import(folder, "exports-9", "p", [json.dumps({"Item": {"id": {"S": "a"}}})])
    response = await import_call(dyn, "exports-9", "p", "dyn-bad-import", **params)
    assert response.status_code == 400
    assert message in response.json()["message"]


async def test_import_reads_the_lines_it_is_given(dyn: Aws, folder: Path) -> None:
    write_import(folder, "exports-9", "bad-json", ["{not json"])
    not_json = await import_call(dyn, "exports-9", "bad-json", "dyn-bad-json")
    assert not_json.status_code == 400
    assert "not JSON" in not_json.json()["message"]
    write_import(folder, "exports-9", "not-item", [json.dumps([1, 2])])
    not_item = await import_call(dyn, "exports-9", "not-item", "dyn-not-item")
    assert not_item.status_code == 400
    assert "not an Item object" in not_item.json()["message"]


async def test_import_of_a_file_that_is_not_gzip_is_refused(dyn: Aws, folder: Path) -> None:
    write_import(folder, "exports-9", "plain", [json.dumps({"Item": {"id": {"S": "a"}}})], gz=False)
    response = await import_call(dyn, "exports-9", "plain", "dyn-plain")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ValidationException")


async def test_import_refuses_more_files_or_items_than_it_reads(
    dyn: Aws, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_import(folder, "exports-9", "many", [json.dumps({"Item": {"id": {"S": "a"}}})])
    write_import(folder, "exports-9", "many/data", [json.dumps({"Item": {"id": {"S": "b"}}})])
    monkeypatch.setattr(files, "MAX_FILES", 1)
    too_many_files = await import_call(dyn, "exports-9", "many", "dyn-many")
    assert too_many_files.json()["__type"].endswith("LimitExceededException")
    monkeypatch.setattr(files, "MAX_FILES", 1000)
    setting(monkeypatch, "FILE_MAX_ITEMS", "1")
    too_many_items = await import_call(dyn, "exports-9", "many", "dyn-many-items")
    assert too_many_items.json()["__type"].endswith("LimitExceededException")


async def test_import_refuses_a_file_longer_than_it_reads(
    dyn: Aws, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_import(folder, "exports-9", "long", [json.dumps({"Item": {"id": {"S": "x" * 3000}}})])
    setting(monkeypatch, "FILE_MAX_BYTES", "1024")
    response = await import_call(dyn, "exports-9", "long", "dyn-long")
    assert response.json()["__type"].endswith("LimitExceededException")


async def test_import_with_a_client_token_repeats_its_answer(dyn: Aws, folder: Path) -> None:
    write_import(folder, "exports-9", "token", [json.dumps({"Item": {"id": {"S": "t"}}})])
    first = await import_call(dyn, "exports-9", "token", "dyn-token", ClientToken="imp-tok-1")
    again = await import_call(dyn, "exports-9", "token", "dyn-token", ClientToken="imp-tok-1")
    assert first.status_code == 200, first.text
    assert again.json() == first.json()


async def test_import_into_an_existing_table_or_another_prefix_is_refused(
    dyn: Aws, folder: Path
) -> None:
    write_import(folder, "exports-9", "exists", [json.dumps({"Item": {"id": {"S": "e"}}})])
    await create(dyn, "dyn-already")
    existing = await import_call(dyn, "exports-9", "exists", "dyn-already")
    assert existing.status_code == 400
    foreign = await import_call(dyn, "exports-9", "exists", "other-copy")
    assert foreign.json()["__type"].endswith("AccessDeniedException")
    bucket = await import_call(dyn, "Bad_Bucket!", "exists", "dyn-bucket")
    assert bucket.status_code == 400

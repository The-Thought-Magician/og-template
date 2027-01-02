"""DynamoDB imports listed through the server's own routes, and a key with no table prefix: it lists
the imports it made, and an empty list of exports and imports when it has no table to name."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key

from .amazon_dynamo_support import call
from .conftest import SECRET, Aws
from .test_data_amazon_calls import dyn, dynamo_on  # noqa: F401
from .test_data_amazon_files import DEFS, KEYS, export, folder, source  # noqa: F401


@pytest.fixture
async def bare(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "bare-key", "bare-key-secret")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "bare-key", "bare-key-secret")


async def test_listing_imports_shows_the_import_a_table_was_made_from(
    dyn: Aws, folder: Path
) -> None:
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
            "TableName": "dyn-listed",
            "KeySchema": KEYS,
            "AttributeDefinitions": DEFS,
            "BillingMode": "PAY_PER_REQUEST",
        },
    )
    assert imported.status_code == 200, imported.text
    import_arn = imported.json()["ImportTableDescription"]["ImportArn"]
    listed = await call(dyn, "ListImports")
    assert listed.status_code == 200, listed.text
    assert [s["ImportArn"] for s in listed.json()["ImportSummaryList"]] == [import_arn]


async def test_a_key_with_no_table_prefix_lists_no_exports_or_imports(bare: Aws) -> None:
    exports = await call(bare, "ListExports")
    assert exports.json() == {"ExportSummaries": []}
    imports = await call(bare, "ListImports")
    assert imports.json() == {"ImportSummaryList": []}

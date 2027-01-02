"""Unit tests of the join of the data services: the claims of each cloud, the Google settings and
key scope, the Table key order, and the Cosmos key name. None needs a database or a network.
"""

import asyncio
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import String
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import data
from app.cloud.call import Refused
from app.cloud.data import amazon, azure_keys, google_documents
from app.cloud.data import google_names as n
from app.cloud.data.google_names import Scope, scope_of
from app.cloud.data.settings_google import load as load_google
from app.cloud.data.tables_azure import AzureEntity
from app.config import Settings
from app.models import CloudKey

COSMOS_HEADERS = {
    "authorization": "type%3Dmaster%26ver%3D1.0%26sig%3Dabc",
    "x-ms-date": "Mon, 01 Jan 2027 00:00:00 GMT",
}
APP = Path(__file__).resolve().parents[2] / "app" / "cloud" / "data"


def test_each_cloud_claims_its_own_request() -> None:
    assert data.claims("/", "", {"x-amz-target": "DynamoDB_20120810.PutItem"})
    assert data.claims("/v1/projects/p/databases/(default)/documents/c/d", "", {})
    assert data.claims("/20190828/tables", "", {})
    assert data.claims("/acct/Tables", "restype=x", {"dataserviceversion": "3.0"})
    assert data.claims("/", "", COSMOS_HEADERS)


def test_no_data_claim_for_other_services() -> None:
    assert not data.claims("/v1/projects/p/topics", "", {})
    assert not data.claims("/", "", {"x-amz-target": "secretsmanager.GetSecretValue"})
    assert not data.claims("/acct/queue/messages", "", {"x-ms-version": "2021-01-01"})


def test_amazon_matches_takes_the_same_arguments_as_the_other_parts() -> None:
    assert amazon.matches("/", "", {"x-amz-target": "DynamoDBStreams_20120810.ListStreams"})
    assert not amazon.matches("/", "", {"x-amz-target": "AmazonSQS.SendMessage"})


def test_google_settings_are_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_DATA_ENABLED", raising=False)
    assert load_google().google_data_enabled is False


def test_google_settings_switch_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_DATA_ENABLED", "true")
    assert load_google().google_data_enabled is True


def test_google_modules_do_not_read_the_main_settings() -> None:
    # Regression: the main Settings has no google_data_* field, so reading it raised on every call.
    for name in ("google.py", "google_query.py", "google_bt_data.py"):
        assert "call.settings.google_data_" not in (APP / name).read_text(), name


def test_scope_takes_the_prefixes_from_the_key_settings() -> None:
    scope = scope_of("k1", {"firestore": "app-", "bigtable": 5})
    assert scope == Scope("k1", "app-", None)
    assert scope_of("k2", None) == Scope("k2", None, None)


def test_a_key_with_a_bigtable_prefix_is_refused_outside_it() -> None:
    n.allowed("app-", "app-table")
    with pytest.raises(Refused) as error:
        n.allowed("app-", "other")
    assert error.value.status == 403


def test_a_key_with_a_firestore_prefix_is_refused_outside_it() -> None:
    inside = Scope("k", "app-", None)
    google_documents.may_use(inside, "projects/p/databases/app-db")
    with pytest.raises(Refused):
        google_documents.may_use(inside, "projects/p/databases/other")


def test_table_keys_sort_in_byte_order() -> None:
    # The Table service orders by PartitionKey and RowKey as bytes; the column must say so.
    for column in (AzureEntity.__table__.c.partition_key, AzureEntity.__table__.c.row_key):
        assert isinstance(column.type, String) and column.type.collation == "C"


class _Session:
    def __init__(self, existing: object | None) -> None:
        self.existing = existing
        self.added: list[CloudKey] = []

    async def get(self, model: type, key: str) -> object | None:
        return self.existing

    def add(self, row: CloudKey) -> None:
        self.added.append(row)


def test_a_second_cosmos_key_with_one_name_is_refused_in_a_sentence() -> None:
    session = _Session(existing=object())
    with pytest.raises(ValueError, match="already exists"):
        asyncio.run(
            azure_keys.make_cosmos(
                cast(AsyncSession, session), cast(Settings, None), "my-account", None
            )
        )
    assert session.added == []

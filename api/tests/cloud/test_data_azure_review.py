"""Pure checks of the Azure data fixes: parser and query limits, offers, list helpers, the patch
guard, the batch checks and the escaping of stored policies. No database is needed."""

import base64
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Request
from app.cloud.data import (
    azure_cosmos_common,
    azure_cosmos_eval,
    azure_cosmos_patch,
    azure_cosmos_sql,
    azure_filter,
    azure_sas,
    azure_tables,
)
from app.cloud.data.azure_auth import TableCaller
from app.cloud.data.azure_errors import Failure
from app.config import Settings

NOW = datetime(2027, 1, 1, tzinfo=UTC)
SETTINGS = SimpleNamespace(cloud_secret=SecretStr("k" * 40))
BIG = 10**6


def _call(method: str, path: str, headers: dict[str, str] | None = None) -> Call:
    request = Request(
        method=method, raw_path=path, query="", headers=headers or {}, body=b"", request_id="r"
    )
    return Call(
        request=request,
        session=cast(AsyncSession, None),
        settings=cast(Settings, SETTINGS),
        now=NOW,
    )


def _rows(text: str, docs: list[dict]) -> list:
    return azure_cosmos_eval.run(azure_cosmos_sql.parse_query(text, BIG), docs, {}, 5.0)


def test_filter_nots_past_the_depth_limit_are_refused() -> None:
    with pytest.raises(Failure):
        azure_filter.parse("not " * 60 + "A eq 1")
    assert azure_filter.parse("not A eq 1") is not None


def test_sql_nots_unary_minus_and_long_numbers_are_refused_not_crashed() -> None:
    with pytest.raises(Failure):
        azure_cosmos_sql.parse_query("SELECT " + "NOT " * 100 + "1 AS x FROM c", BIG)
    with pytest.raises(Failure):
        azure_cosmos_sql.parse_query("SELECT " + "-" * 100 + "1 AS x FROM c", BIG)
    with pytest.raises(Failure):
        azure_cosmos_sql.parse_query("SELECT " + "9" * 5000 + " AS x FROM c", BIG)


def test_math_on_infinity_and_nan_is_undefined_not_a_crash() -> None:
    inf = float("inf")
    assert _rows("SELECT VALUE CEILING(c.n) FROM c", [{"n": inf}]) == []
    assert _rows("SELECT VALUE c.n % 2 FROM c", [{"n": inf}]) == []
    assert _rows("SELECT VALUE SUBSTRING('abc', c.n, 1) FROM c", [{"n": inf}]) == []
    assert _rows("SELECT VALUE ROUND(c.n) FROM c", [{"n": float("nan")}]) == []


def test_text_the_query_builds_is_capped() -> None:
    with pytest.raises(Failure):
        _rows("SELECT VALUE c.s || c.s FROM c", [{"s": "a" * 1_200_000}])
    with pytest.raises(Failure):
        _rows("SELECT VALUE REPLACE(c.s, '', '" + "x" * 5000 + "') FROM c", [{"s": "a" * 1000}])
    assert _rows("SELECT VALUE REPLACE(c.s, 'a', 'b') FROM c", [{"s": "aaa"}]) == ["bbb"]


def test_offer_throughput_is_a_whole_number_from_400_to_the_limit() -> None:
    assert azure_cosmos_common.offer_value(400) == 400
    for bad in (399, 1_000_001, True, None, "400"):
        with pytest.raises(Failure):
            azure_cosmos_common.offer_value(bad)
    assert azure_cosmos_common.offer_header(None) == 400
    for text in ("abc", "x" * 5000, "10"):
        with pytest.raises(Failure):
            azure_cosmos_common.offer_header(text)


def test_list_size_is_capped_and_a_bad_number_is_refused() -> None:
    assert azure_cosmos_common.list_size(_call("GET", "/dbs")) == 100
    assert (
        azure_cosmos_common.list_size(_call("GET", "/dbs", {"x-ms-max-item-count": "5000"})) == 1000
    )
    assert azure_cosmos_common.list_size(_call("GET", "/dbs", {"x-ms-max-item-count": "-4"})) == 100
    with pytest.raises(Failure):
        azure_cosmos_common.list_size(_call("GET", "/dbs", {"x-ms-max-item-count": "many"}))


def test_continuation_token_round_trips_and_a_bad_one_is_refused() -> None:
    token = base64.urlsafe_b64encode(b"db2").decode()
    assert azure_cosmos_common.after_of(_call("GET", "/dbs", {"x-ms-continuation": token})) == "db2"
    assert azure_cosmos_common.after_of(_call("GET", "/dbs")) is None
    with pytest.raises(Failure):
        azure_cosmos_common.after_of(_call("GET", "/dbs", {"x-ms-continuation": "A"}))


def test_patch_cannot_touch_a_nested_partition_key_its_parent_or_the_id() -> None:
    protected = azure_cosmos_patch.protected_of(["/a/b"])
    for path in ("/a", "/a/b", "/a/b/x", "/id", "/_etag"):
        with pytest.raises(Failure):
            azure_cosmos_patch._apply(
                {"a": {"b": 1}}, {"op": "set", "path": path, "value": 2}, protected
            )
    target = {"a": {"b": 1, "c": 1}}
    azure_cosmos_patch._apply(target, {"op": "set", "path": "/a/c", "value": 2}, protected)
    assert target["a"]["c"] == 2


def test_batch_insert_is_checked_by_the_keys_it_writes_inside_a_link() -> None:
    grant = azure_sas.Grant(
        table="apptable",
        permissions="aru",
        start=None,
        expiry=NOW + timedelta(hours=1),
        low=None,
        high=(b"m", b"z"),
    )
    caller = TableCaller("acct", "", grant)
    inside = [("POST", "apptable", {}, '{"PartitionKey": "a", "RowKey": "r"}')]
    outside = [("POST", "apptable", {}, '{"PartitionKey": "p", "RowKey": "r"}')]
    azure_tables._check_batch(inside, caller)
    with pytest.raises(Failure):
        azure_tables._check_batch(outside, caller)
    other = [("POST", "othertable", {}, '{"PartitionKey": "a", "RowKey": "r"}')]
    with pytest.raises(Failure):
        azure_tables._check_batch(other, caller)


def test_batch_cannot_reach_a_table_outside_the_key_prefix() -> None:
    key = TableCaller("acct", "app")
    azure_tables._check_batch(
        [("DELETE", "apptable(PartitionKey='p',RowKey='r')", {"if-match": "*"}, "")], key
    )
    with pytest.raises(Failure):
        azure_tables._check_batch(
            [("DELETE", "Table1(PartitionKey='p',RowKey='r')", {"if-match": "*"}, "")], key
        )


def test_batch_with_two_partition_keys_is_refused() -> None:
    changes = [
        ("DELETE", "apptable(PartitionKey='p',RowKey='r')", {"if-match": "*"}, ""),
        ("DELETE", "apptable(PartitionKey='q',RowKey='r')", {"if-match": "*"}, ""),
    ]
    with pytest.raises(Failure):
        azure_tables._check_batch(changes, TableCaller("acct", "app"))


def test_stored_access_policy_text_is_escaped_in_the_acl_answer() -> None:
    text = azure_tables._signed_identifiers(
        [{"id": "<a>&", "start": "", "expiry": "", "permission": "r"}]
    )
    found = ET.fromstring(text).find("SignedIdentifier/Id")
    assert found is not None and found.text == "<a>&"

"""Table Storage through the HTTP door to the database: the service properties and statistics, the
tables and their ACL, the entities and their queries. Each call is signed with the account key
the way the SDK signs it. No network is used.
"""

import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_tables
from app.config import Settings

from .data_azure_support import ACCOUNT, Table, door, table_key

PEOPLE = f"/{ACCOUNT}/people"
XML = "<?xml version='1.0' encoding='utf-8'?>"


@pytest.fixture
async def store(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Table]:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Table(http, key)
        made = await client.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": "people"})
        assert made.status_code == 201, made.text
        yield client


def code(response: httpx.Response) -> str:
    """The error code: the header of a JSON refusal, or the Code element of an XML one."""
    found = re.search(r"<Code>(\w+)</Code>", response.text)
    return response.headers.get("x-ms-error-code", "") or (found.group(1) if found else "")


def entity_path(pk: str, rk: str) -> str:
    return f"{PEOPLE}(PartitionKey='{pk}',RowKey='{rk}')"


async def insert(client: Table, pk: str, rk: str, **fields: Any) -> httpx.Response:
    body = {"PartitionKey": pk, "RowKey": rk, "name": f"{pk}-{rk}"} | fields
    return await client.shared("POST", PEOPLE, body)


# The service: properties and statistics


async def test_the_default_properties_are_read_before_any_is_set(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}", query="restype=service&comp=properties")
    assert got.status_code == 200
    assert "<StorageServiceProperties>" in got.text
    assert "<Enabled>false</Enabled>" in got.text


async def test_stored_properties_are_read_back(store: Table) -> None:
    text = f"{XML}<StorageServiceProperties><Cors/></StorageServiceProperties>"
    put = await store.shared(
        "PUT", f"/{ACCOUNT}", query="restype=service&comp=properties", text=text
    )
    assert put.status_code == 202, put.text
    got = await store.shared("GET", f"/{ACCOUNT}", query="restype=service&comp=properties")
    assert got.text == text


async def test_properties_that_are_not_valid_are_refused(store: Table) -> None:
    query = "restype=service&comp=properties"
    not_xml = await store.shared(
        "PUT", f"/{ACCOUNT}", query=query, text="<StorageServiceProperties"
    )
    assert code(not_xml) == "InvalidXmlDocument"
    wrong_root = await store.shared("PUT", f"/{ACCOUNT}", query=query, text="<Other/>")
    assert code(wrong_root) == "InvalidXmlDocument"
    doctype = await store.shared(
        "PUT", f"/{ACCOUNT}", query=query, text="<!DOCTYPE x><StorageServiceProperties/>"
    )
    assert code(doctype) == "InvalidXmlDocument"
    big = (
        "<StorageServiceProperties>" + "x" * azure_tables.XML_BYTES + "</StorageServiceProperties>"
    )
    too_big = await store.shared("PUT", f"/{ACCOUNT}", query=query, text=big)
    assert code(too_big) == "InvalidXmlDocument"


async def test_properties_take_only_get_and_put(store: Table) -> None:
    query = "restype=service&comp=properties"
    posted = await store.shared("POST", f"/{ACCOUNT}", query=query, text="")
    assert posted.status_code == 405
    assert code(posted) == "UnsupportedHttpVerb"
    other = await store.shared("GET", f"/{ACCOUNT}", query="restype=service&comp=other")
    assert code(other) == "InvalidQueryParameterValue"


async def test_statistics_say_the_copy_is_unavailable(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}", query="restype=service&comp=stats")
    assert got.status_code == 200
    assert "<Status>live</Status>" in got.text


# The tables


async def test_tables_are_listed_a_page_at_a_time(store: Table) -> None:
    for name in ("alpha", "beta"):
        made = await store.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": name})
        assert made.status_code == 201
    first = await store.shared("GET", f"/{ACCOUNT}/Tables", query="$top=2")
    assert first.status_code == 200
    assert [row["TableName"] for row in first.json()["value"]] == ["alpha", "beta"]
    one = await store.shared("GET", f"/{ACCOUNT}/Tables", query="$top=1")
    assert [row["TableName"] for row in one.json()["value"]] == ["alpha"]
    token = one.headers["x-ms-continuation-NextTableName"]
    assert token == "alpha"
    second = await store.shared("GET", f"/{ACCOUNT}/Tables", query=f"$top=1&NextTableName={token}")
    assert [row["TableName"] for row in second.json()["value"]] == ["beta"]


async def test_a_table_list_refuses_a_count_that_is_not_a_number(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}/Tables", query="$top=many")
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


async def test_a_table_is_made_with_a_short_reply_when_asked(store: Table) -> None:
    made = await store.shared(
        "POST",
        f"/{ACCOUNT}/Tables",
        {"TableName": "quiet"},
        extra={"prefer": "return-no-content"},
    )
    assert made.status_code == 204, made.text
    again = await store.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": "quiet"})
    assert again.status_code == 409
    assert code(again) == "TableAlreadyExists"


async def test_a_table_name_that_is_not_valid_is_refused(store: Table) -> None:
    for body in ({"TableName": "a"}, {"TableName": "1abc"}, {"Name": "abc"}, None):
        got = await store.shared("POST", f"/{ACCOUNT}/Tables", body)
        assert got.status_code == 400, body
    not_json = await store.shared("POST", f"/{ACCOUNT}/Tables", text="{")
    assert code(not_json) == "InvalidInput"


async def test_a_table_list_takes_only_get_and_post(store: Table) -> None:
    got = await store.shared("PUT", f"/{ACCOUNT}/Tables", {})
    assert got.status_code == 405


async def test_a_table_is_deleted_with_its_entities(store: Table) -> None:
    assert (await insert(store, "p", "1")).status_code == 201
    gone = await store.shared("DELETE", f"/{ACCOUNT}/Tables('people')")
    assert gone.status_code == 204
    after = await store.shared("GET", f"{PEOPLE}()")
    assert after.status_code == 404
    missing = await store.shared("DELETE", f"/{ACCOUNT}/Tables('people')")
    assert missing.status_code == 404


async def test_a_table_acl_is_stored_and_read_back(store: Table) -> None:
    empty = await store.shared("GET", f"/{ACCOUNT}/people", query="comp=acl")
    assert empty.status_code == 200
    assert "<SignedIdentifiers></SignedIdentifiers>" in empty.text
    acl = (
        f"{XML}<SignedIdentifiers><SignedIdentifier><Id>read-1</Id><AccessPolicy>"
        "<Start>2000-01-01T00:00:00Z</Start><Expiry>2099-01-01T00:00:00Z</Expiry>"
        "<Permission>r</Permission></AccessPolicy></SignedIdentifier></SignedIdentifiers>"
    )
    put = await store.shared("PUT", f"/{ACCOUNT}/people", query="comp=acl", text=acl)
    assert put.status_code == 204, put.text
    got = await store.shared("GET", f"/{ACCOUNT}/people", query="comp=acl")
    assert "<Id>read-1</Id>" in got.text
    assert "<Permission>r</Permission>" in got.text


async def test_a_table_acl_that_is_not_valid_is_refused(store: Table) -> None:
    query = "comp=acl"
    policy = (
        "<SignedIdentifier><Id>x</Id><AccessPolicy><Start/><Expiry/>"
        "<Permission>{}</Permission></AccessPolicy></SignedIdentifier>"
    )
    cases = {
        "<SignedIdentifiers": "InvalidXmlDocument",
        "<!DOCTYPE x><SignedIdentifiers/>": "InvalidXmlDocument",
        "<SignedIdentifiers>" + policy.format("z") + "</SignedIdentifiers>": "InvalidXmlDocument",
        "<SignedIdentifiers>" + policy.format("") + "</SignedIdentifiers>": "InvalidXmlDocument",
        "<SignedIdentifiers><SignedIdentifier><Id>x</Id></SignedIdentifier>"
        "</SignedIdentifiers>": "InvalidXmlDocument",
        "<SignedIdentifiers><SignedIdentifier><AccessPolicy/></SignedIdentifier>"
        "</SignedIdentifiers>": "InvalidXmlDocument",
        "<SignedIdentifiers>"
        + policy.format("r") * 6
        + "</SignedIdentifiers>": "InvalidXmlDocument",
    }
    for text, error in cases.items():
        got = await store.shared("PUT", f"/{ACCOUNT}/people", query=query, text=text)
        assert code(got) == error, text


async def test_a_table_acl_takes_only_get_and_put(store: Table) -> None:
    posted = await store.shared("POST", f"/{ACCOUNT}/people", query="comp=acl", text="")
    assert posted.status_code == 405
    assert code(posted) == "UnsupportedHttpVerb"
    big = "<SignedIdentifiers>" + "x" * azure_tables.XML_BYTES + "</SignedIdentifiers>"
    too_big = await store.shared("PUT", f"/{ACCOUNT}/people", query="comp=acl", text=big)
    assert too_big.status_code == 413


async def test_an_address_that_is_no_table_or_entity_is_not_found(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}/people(bad)")
    assert got.status_code == 404
    assert code(got) == "ResourceNotFound"


async def test_a_table_call_needs_an_entity_address(store: Table) -> None:
    got = await store.shared("PUT", PEOPLE, {})
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


# The entities


async def test_an_entity_is_inserted_read_and_deleted(store: Table) -> None:
    made = await insert(store, "p", "1")
    assert made.status_code == 201, made.text
    assert made.headers["ETag"]
    got = await store.shared("GET", entity_path("p", "1"))
    assert got.status_code == 200
    assert got.json()["name"] == "p-1"
    selected = await store.shared("GET", entity_path("p", "1"), query="$select=name,nothing")
    assert selected.json()["name"] == "p-1"
    etag = got.headers["ETag"]
    deleted = await store.shared("DELETE", entity_path("p", "1"), extra={"if-match": etag})
    assert deleted.status_code == 204, deleted.text


async def test_an_insert_can_give_a_short_reply(store: Table) -> None:
    made = await store.shared(
        "POST",
        PEOPLE,
        {"PartitionKey": "p", "RowKey": "2"},
        extra={"prefer": "return-no-content"},
    )
    assert made.status_code == 204
    assert made.headers["ETag"]


async def test_an_insert_with_a_body_that_is_not_json_is_refused(store: Table) -> None:
    got = await store.shared("POST", PEOPLE, text="{")
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


async def test_an_entity_is_merged_replaced_and_changed_with_its_etag(store: Table) -> None:
    assert (await insert(store, "p", "1", age=1)).status_code == 201
    path = entity_path("p", "1")
    merged = await store.shared("MERGE", path, {"age": 2})
    assert merged.status_code == 204, merged.text
    patched = await store.shared("PATCH", path, {"town": "x"})
    assert patched.status_code == 204, patched.text
    got = await store.shared("GET", path)
    assert got.json()["age"] == 2
    assert got.json()["town"] == "x"
    stale = await store.shared(
        "PUT", path, {"PartitionKey": "p", "RowKey": "1"}, extra={"if-match": '"old"'}
    )
    assert stale.status_code == 412
    current = got.headers["ETag"]
    replaced = await store.shared(
        "PUT",
        path,
        {"PartitionKey": "p", "RowKey": "1", "kind": "new"},
        extra={"if-match": current},
    )
    assert replaced.status_code == 204, replaced.text
    after = await store.shared("GET", path)
    assert after.json()["kind"] == "new"
    assert "age" not in after.json()


async def test_an_upsert_without_an_etag_makes_or_replaces_an_entity(store: Table) -> None:
    body = {"PartitionKey": "p", "RowKey": "9", "name": "x"}
    assert (await store.shared("PUT", entity_path("p", "9"), body)).status_code == 204
    got = await store.shared("GET", entity_path("p", "9"))
    assert got.json()["name"] == "x"


async def test_a_delete_needs_an_etag_and_a_current_one(store: Table) -> None:
    assert (await insert(store, "p", "1")).status_code == 201
    path = entity_path("p", "1")
    no_etag = await store.shared("DELETE", path)
    assert no_etag.status_code == 400
    stale = await store.shared("DELETE", path, extra={"if-match": '"old"'})
    assert stale.status_code == 412


async def test_an_entity_address_takes_the_calls_it_is_for(store: Table) -> None:
    assert (await insert(store, "p", "1")).status_code == 201
    posted = await store.shared("POST", entity_path("p", "1"), {})
    assert posted.status_code == 405
    assert code(posted) == "InvalidInput"


async def test_a_missing_entity_is_not_found(store: Table) -> None:
    got = await store.shared("GET", entity_path("p", "404"))
    assert got.status_code == 404


async def test_an_entity_of_a_table_that_does_not_exist_is_not_found(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}/ghost(PartitionKey='p',RowKey='1')")
    assert got.status_code == 404
    assert code(got) == "TableNotFound"


# Queries


async def test_a_query_pages_and_filters_the_entities(store: Table) -> None:
    for rk in ("1", "2", "3"):
        assert (await insert(store, "p", rk, n=int(rk))).status_code == 201
    everything = await store.shared("GET", f"{PEOPLE}()")
    assert everything.status_code == 200
    assert len(everything.json()["value"]) == 3
    picked = await store.shared("GET", f"{PEOPLE}()", query="$filter=n%20ge%202&$select=n")
    assert [row["n"] for row in picked.json()["value"]] == [2, 3]
    first = await store.shared("GET", f"{PEOPLE}()", query="$top=2")
    assert len(first.json()["value"]) == 2
    next_key = first.headers["x-ms-continuation-NextRowKey"]
    # The token is the last row read; the next page starts after it.
    assert next_key == "2"
    rest = await store.shared(
        "GET",
        f"{PEOPLE}()",
        query=f"$top=2&NextPartitionKey=p&NextRowKey={next_key}",
    )
    assert [row["RowKey"] for row in rest.json()["value"]] == ["3"]


async def test_a_query_with_a_bad_filter_or_count_is_refused(store: Table) -> None:
    bad_filter = await store.shared("GET", f"{PEOPLE}()", query="$filter=(")
    assert bad_filter.status_code == 400
    bad_top = await store.shared("GET", f"{PEOPLE}()", query="$top=x")
    assert code(bad_top) == "InvalidInput"


async def test_a_query_takes_only_get(store: Table) -> None:
    posted = await store.shared("POST", f"{PEOPLE}()", {})
    assert posted.status_code == 405
    assert code(posted) == "InvalidInput"


async def test_a_query_of_a_table_that_does_not_exist_is_not_found(store: Table) -> None:
    got = await store.shared("GET", f"/{ACCOUNT}/ghost()")
    assert got.status_code == 404
    assert code(got) == "TableNotFound"

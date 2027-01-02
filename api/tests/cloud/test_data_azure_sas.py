"""Shared access signatures of Table Storage, through the HTTP door to the database.

The links are signed here the way the Azure Tables SDK signs them (twelve fields joined by new
lines), and the tables are made with a Shared Key. A link covers one table, some letters, a time
window and maybe a key range; anything else is refused with AuthorizationFailure (403).
Times are fixed: 2099 is far in the future and 2000 is long past, so no test depends on the clock.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_sas
from app.config import Settings

from .data_azure_support import ACCOUNT, Table, door, table_key

FUTURE = "2099-01-01T00:00:00Z"
PAST = "2000-01-01T00:00:00Z"


@pytest.fixture
async def table(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Table]:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Table(http, key)
        made = await client.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": "people"})
        assert made.status_code == 201, made.text
        yield client


async def insert(client: Table, pk: str, rk: str) -> None:
    body = {"PartitionKey": pk, "RowKey": rk, "name": f"{pk}-{rk}"}
    assert (await client.shared("POST", f"/{ACCOUNT}/people", body)).status_code == 201


def entity(pk: str, rk: str) -> str:
    return f"/{ACCOUNT}/people(PartitionKey='{pk}',RowKey='{rk}')"


def code(response: httpx.Response) -> str:
    return response.headers.get("x-ms-error-code", "")


async def test_full_link_inserts_reads_and_queries(table: Table) -> None:
    fields = table.sign("people", sp="raud", se=FUTURE)
    made = await table.link(
        "POST",
        f"/{ACCOUNT}/people",
        fields,
        {"PartitionKey": "p1", "RowKey": "r1", "name": "p1-r1"},
    )
    assert made.status_code == 201, made.text
    got = await table.link("GET", entity("p1", "r1"), fields)
    assert got.status_code == 200
    assert got.json()["name"] == "p1-r1"
    listed = await table.link("GET", f"/{ACCOUNT}/people()", fields)
    assert listed.status_code == 200
    assert [row["RowKey"] for row in listed.json()["value"]] == ["r1"]


async def test_link_update_and_delete_need_their_letters(table: Table) -> None:
    await insert(table, "p1", "r1")
    reader = table.sign("people", sp="r", se=FUTURE)
    refused = await table.link("DELETE", entity("p1", "r1"), reader, extra={"if-match": "*"})
    assert refused.status_code == 403
    assert code(refused) == "AuthorizationFailure"
    writer = table.sign("people", sp="ud", se=FUTURE)
    merged = await table.link("PATCH", entity("p1", "r1"), writer, {"note": "x"})
    assert merged.status_code == 204, merged.text
    removed = await table.link("DELETE", entity("p1", "r1"), writer, extra={"if-match": "*"})
    assert removed.status_code == 204, removed.text
    assert (await table.shared("GET", entity("p1", "r1"))).status_code == 404


async def test_read_only_link_refuses_insert(table: Table) -> None:
    fields = table.sign("people", sp="r", se=FUTURE)
    refused = await table.link(
        "POST", f"/{ACCOUNT}/people", fields, {"PartitionKey": "p", "RowKey": "q"}
    )
    assert refused.status_code == 403
    assert code(refused) == "AuthorizationFailure"


async def test_link_refuses_another_table(table: Table) -> None:
    assert (
        await table.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": "other"})
    ).status_code == 201
    fields = table.sign("other", sp="raud", se=FUTURE)
    refused = await table.link("GET", f"/{ACCOUNT}/people()", fields)
    assert refused.status_code == 403


async def test_link_refuses_table_level_calls(table: Table) -> None:
    fields = table.sign("people", sp="raud", se=FUTURE)
    listed = await table.link("GET", f"/{ACCOUNT}/Tables", fields)
    assert listed.status_code == 403
    dropped = await table.link("DELETE", f"/{ACCOUNT}/Tables('people')", fields)
    assert dropped.status_code == 403
    created = await table.link("POST", f"/{ACCOUNT}/Tables", fields, {"TableName": "made"})
    assert created.status_code == 403
    acl = await table.link("POST", f"/{ACCOUNT}/people", fields | {"comp": "acl"}, {})
    assert acl.status_code == 403


async def test_range_link_covers_only_its_keys(table: Table) -> None:
    await insert(table, "p1", "r1")
    await insert(table, "p1", "r9")
    fields = table.sign("people", sp="r", se=FUTURE, spk="p1", srk="r1", epk="p1", erk="r5")
    assert (await table.link("GET", entity("p1", "r1"), fields)).status_code == 200
    outside = await table.link("GET", entity("p1", "r9"), fields)
    assert outside.status_code == 403
    listed = await table.link("GET", f"/{ACCOUNT}/people()", fields)
    assert [row["RowKey"] for row in listed.json()["value"]] == ["r1"]


async def test_link_times_are_checked(table: Table) -> None:
    expired = table.sign("people", sp="r", se=PAST)
    not_yet = table.sign("people", sp="r", st=FUTURE, se="2100-01-01T00:00:00Z")
    assert (await table.link("GET", f"/{ACCOUNT}/people()", expired)).status_code == 403
    assert (await table.link("GET", f"/{ACCOUNT}/people()", not_yet)).status_code == 403


async def test_changed_signature_is_refused(table: Table) -> None:
    fields = table.sign("people", sp="raud", se=FUTURE)
    other = table.sign("people", sp="raud", se="2098-01-01T00:00:00Z")
    forged = fields | {"sig": other["sig"]}
    refused = await table.link("GET", f"/{ACCOUNT}/people()", forged)
    assert refused.status_code == 403


async def test_ip_and_https_limits_are_refused(table: Table) -> None:
    with_ip = table.sign("people", sp="r", se=FUTURE, sip="10.0.0.1")
    https_only = table.sign("people", sp="r", se=FUTURE, spr="https")
    assert (await table.link("GET", f"/{ACCOUNT}/people()", with_ip)).status_code == 403
    assert (await table.link("GET", f"/{ACCOUNT}/people()", https_only)).status_code == 403


async def test_stored_policy_sets_the_letters(table: Table) -> None:
    acl = (
        "<SignedIdentifiers><SignedIdentifier><Id>pol1</Id><AccessPolicy>"
        "<Permission>r</Permission><Expiry>2099-01-01T00:00:00Z</Expiry>"
        "</AccessPolicy></SignedIdentifier></SignedIdentifiers>"
    )
    set_acl = await table.shared("PUT", f"/{ACCOUNT}/people", query="comp=acl", text=acl)
    assert set_acl.status_code == 204, set_acl.text
    fields = table.sign("people", si="pol1")
    assert (await table.link("GET", f"/{ACCOUNT}/people()", fields)).status_code == 200
    refused = await table.link(
        "POST", f"/{ACCOUNT}/people", fields, {"PartitionKey": "p", "RowKey": "q"}
    )
    assert refused.status_code == 403
    unknown = table.sign("people", si="nope")
    assert (await table.link("GET", f"/{ACCOUNT}/people()", unknown)).status_code == 403


def test_string_to_sign_has_twelve_fields() -> None:
    text = azure_sas.string_to_sign("acct", "People", {"sp": "r", "se": FUTURE, "tn": "People"})
    lines = text.split("\n")
    assert len(lines) == 12
    assert lines[3] == "/table/acct/people"
    assert lines[2] == FUTURE


def test_query_values_keep_plus_signs() -> None:
    values = azure_sas.query_values("sig=A%2BB%3D&tn=people&se=2099-01-01T00%3A00%3A00Z&x")
    assert values["sig"] == "A+B="
    assert values["se"] == FUTURE
    assert values["x"] == ""
    assert azure_sas.query_values("a=1&&b=2") == {"a": "1", "b": "2"}


async def test_a_range_link_from_a_start_key_covers_the_keys_from_it(table: Table) -> None:
    await insert(table, "a", "1")
    await insert(table, "z", "1")
    fields = table.sign("people", sp="r", se=FUTURE, spk="m", srk="")
    below = await table.link("GET", entity("a", "1"), fields)
    assert below.status_code == 403
    above = await table.link("GET", entity("z", "1"), fields)
    assert above.status_code == 200, above.text


async def test_a_link_needs_a_signature_and_sound_letters_and_times(table: Table) -> None:
    await insert(table, "a", "1")
    signed = table.sign("people", sp="r", se=FUTURE)
    empty_sig = await table.link("GET", entity("a", "1"), signed | {"sig": ""})
    assert empty_sig.status_code == 403
    bad_time = table.sign("people", sp="r", se="tomorrow")
    refused_time = await table.link("GET", entity("a", "1"), bad_time)
    assert refused_time.status_code == 403
    assert "UTC time" in refused_time.text
    bad_letters = table.sign("people", sp="z", se=FUTURE)
    refused_letters = await table.link("GET", entity("a", "1"), bad_letters)
    assert refused_letters.status_code == 403
    assert "permission letters" in refused_letters.text
    no_expiry = table.sign("people", sp="r")
    refused_expiry = await table.link("GET", entity("a", "1"), no_expiry)
    assert refused_expiry.status_code == 403
    assert "expiry" in refused_expiry.text


async def test_a_range_end_needs_its_partition_key_and_row_key(table: Table) -> None:
    await insert(table, "a", "1")
    half = table.sign("people", sp="r", se=FUTURE, epk="z")
    refused = await table.link("GET", entity("a", "1"), half)
    assert refused.status_code == 403
    assert "both an end partition key and an end row key" in refused.text

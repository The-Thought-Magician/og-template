"""Table Storage batches through the HTTP door: one changeset of entity changes, all or nothing,
and the refusals of a batch that is not valid. No network is used.
"""

import json
import re
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_batch
from app.config import Settings

from .data_azure_support import ACCOUNT, Table, door, table_key

PEOPLE = f"/{ACCOUNT}/people"
BATCH = f"/{ACCOUNT}/$batch"
CONTENT = "multipart/mixed; boundary=batch_1"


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


def change(
    verb: str,
    path: str,
    body: dict | None = None,
    if_match: str | None = None,
    raw: str | None = None,
) -> str:
    """One HTTP message of a changeset: its request line, headers, a blank line and the body."""
    lines = [f"{verb} https://{ACCOUNT}.table.core.windows.net{path} HTTP/1.1"]
    lines.append("Content-Type: application/json")
    if if_match is not None:
        lines.append(f"If-Match: {if_match}")
    text = raw if raw is not None else ("" if body is None else json.dumps(body))
    return "\n".join(lines) + "\n\n" + text


def batch(changes: list[str], outer: str = "batch_1", inner: str = "changeset_1") -> str:
    """A batch body: one changeset part that holds each change."""
    parts = "".join(
        f"--{inner}\nContent-Type: application/http\nContent-Transfer-Encoding: binary\n\n{item}\n"
        for item in changes
    )
    return (
        f"--{outer}\nContent-Type: multipart/mixed; boundary={inner}\n\n"
        f"{parts}--{inner}--\n--{outer}--\n"
    )


async def send(store: Table, text: str | bytes, content: str = CONTENT) -> httpx.Response:
    return await store.shared("POST", BATCH, text=text, extra={"content-type": content})


def insert_of(rk: str, **fields: object) -> str:
    body = {"PartitionKey": "p", "RowKey": rk, "name": f"n{rk}"} | fields
    return change("POST", PEOPLE, body)


async def test_a_batch_of_inserts_is_made_in_one_call(store: Table) -> None:
    got = await send(store, batch([insert_of("1"), insert_of("2")]))
    assert got.status_code == 202, got.text
    assert got.text.count("HTTP/1.1 201 Created") == 2
    one = await store.shared("GET", f"{PEOPLE}(PartitionKey='p',RowKey='2')")
    assert one.json()["name"] == "n2"


async def test_a_batch_changes_entities_in_place(store: Table) -> None:
    for rk in ("1", "3"):
        assert (
            await store.shared(
                "POST", PEOPLE, {"PartitionKey": "p", "RowKey": rk, "name": f"n{rk}"}
            )
        ).status_code == 201
    changes = [
        change("MERGE", f"{PEOPLE}(PartitionKey='p',RowKey='1')", {"age": 5}, if_match="*"),
        change("PUT", f"{PEOPLE}(PartitionKey='p',RowKey='2')", {"kind": "new"}),
        change("DELETE", f"{PEOPLE}(PartitionKey='p',RowKey='3')", if_match="*"),
    ]
    got = await send(store, batch(changes))
    assert got.status_code == 202, got.text
    assert got.text.count("HTTP/1.1 204 No Content") == 3
    merged = await store.shared("GET", f"{PEOPLE}(PartitionKey='p',RowKey='1')")
    assert merged.json()["age"] == 5
    assert merged.json()["name"] == "n1"
    assert (await store.shared("GET", f"{PEOPLE}(PartitionKey='p',RowKey='3')")).status_code == 404


async def test_a_batch_with_a_change_that_fails_changes_nothing(store: Table) -> None:
    assert (
        await store.shared("POST", PEOPLE, {"PartitionKey": "p", "RowKey": "1"})
    ).status_code == 201
    got = await send(store, batch([insert_of("2"), insert_of("1")]))
    assert got.status_code == 409
    assert (await store.shared("GET", f"{PEOPLE}(PartitionKey='p',RowKey='2')")).status_code == 404


async def test_a_delete_in_a_batch_needs_its_etag(store: Table) -> None:
    assert (
        await store.shared("POST", PEOPLE, {"PartitionKey": "p", "RowKey": "1"})
    ).status_code == 201
    got = await send(store, batch([change("DELETE", f"{PEOPLE}(PartitionKey='p',RowKey='1')")]))
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


async def test_a_batch_without_a_multipart_boundary_is_refused(store: Table) -> None:
    got = await send(store, batch([insert_of("1")]), content="multipart/mixed")
    assert got.status_code == 400
    assert "boundary" in got.text


async def test_a_batch_that_is_not_utf8_is_refused(store: Table) -> None:
    got = await send(store, b"\xff\xfe\x00")
    assert got.status_code == 400
    assert "UTF-8" in got.text


async def test_a_batch_that_is_too_large_is_refused(store: Table) -> None:
    got = await send(store, "x" * (azure_batch.MAX_BYTES + 1))
    assert got.status_code == 413


async def test_a_batch_holds_exactly_one_changeset(store: Table) -> None:
    text = batch([insert_of("1")]) + batch([insert_of("2")])
    got = await send(store, text)
    assert got.status_code == 400
    assert "exactly one changeset" in got.text


async def test_a_changeset_needs_a_boundary(store: Table) -> None:
    text = "--batch_1\nContent-Type: multipart/mixed\n\nhello\n--batch_1--\n"
    got = await send(store, text)
    assert got.status_code == 400
    assert "changeset needs a boundary" in got.text


async def test_a_batch_holds_from_one_to_a_hundred_changes(store: Table) -> None:
    empty = await send(store, batch([]))
    assert empty.status_code == 400
    many = [insert_of(str(number)) for number in range(azure_batch.MAX_OPERATIONS + 1)]
    too_many = await send(store, batch(many))
    assert too_many.status_code == 400
    assert "1 to 100" in too_many.text


async def test_a_batch_takes_only_changes(store: Table) -> None:
    got = await send(store, batch([change("GET", PEOPLE)]))
    assert got.status_code == 400
    assert "Only changes" in got.text
    no_path = await send(store, batch(["POST"]))
    assert no_path.status_code == 400
    assert "Only changes" in no_path.text


async def test_a_change_needs_an_entity_address(store: Table) -> None:
    got = await send(store, batch(["PUT https://x.example/sasacct/bad!name HTTP/1.1\n\n{}"]))
    assert got.status_code == 400
    assert "entity address" in got.text
    no_key = await send(store, batch([change("PUT", PEOPLE, {})]))
    assert no_key.status_code == 400
    assert "entity address" in no_key.text


async def test_an_insert_body_must_be_a_json_object(store: Table) -> None:
    not_json = await send(store, batch([change("POST", PEOPLE, raw="{")]))
    assert not_json.status_code == 400
    assert "not JSON" in not_json.text
    listed = await send(store, batch([change("POST", PEOPLE, raw="[1]")]))
    assert listed.status_code == 400
    assert "not a JSON object" in listed.text


async def test_the_changes_of_a_batch_share_one_table_and_partition(store: Table) -> None:
    other_table = await send(
        store,
        batch(
            [
                insert_of("1"),
                change("POST", f"/{ACCOUNT}/other", {"PartitionKey": "p", "RowKey": "2"}),
            ]
        ),
    )
    assert other_table.status_code == 400
    assert "same table" in other_table.text
    other_partition = await send(
        store,
        batch(
            [
                insert_of("1"),
                change("POST", PEOPLE, {"PartitionKey": "q", "RowKey": "2"}),
            ]
        ),
    )
    assert other_partition.status_code == 400
    assert "one PartitionKey" in other_partition.text
    twice = await send(store, batch([insert_of("1"), insert_of("1")]))
    assert twice.status_code == 400
    assert "only once" in twice.text


async def test_a_change_address_may_leave_out_the_account(store: Table) -> None:
    got = await send(
        store, batch([change("POST", "/people", {"PartitionKey": "q", "RowKey": "9"})])
    )
    assert got.status_code == 202, got.text
    one = await store.shared("GET", f"{PEOPLE}(PartitionKey='q',RowKey='9')")
    assert one.status_code == 200

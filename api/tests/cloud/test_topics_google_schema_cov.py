"""Pub/Sub schemas through the app's routes: the ways a schema, its revisions, a topic's schema
settings and a message check are refused, and the answers that are given. Each test names what
must hold. No call reaches a real cloud.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud import keys

from .test_topics_google import app, auth_for, http, key, wire  # noqa: F401
from .test_topics_google_pubsub import publish

PS = "/v1/projects/p1"
USER = {
    "type": "record",
    "name": "User",
    "fields": [{"name": "id", "type": "long"}, {"name": "name", "type": "string"}],
}


def avro(doc: str = "") -> str:
    return json.dumps({**USER, "doc": doc} if doc else USER)


async def make_schema(
    http: httpx.AsyncClient, headers: dict[str, str], sid: str, definition: str = ""
) -> dict[str, Any]:
    reply = await http.post(
        f"{PS}/schemas?schemaId={sid}",
        headers=headers,
        json={"type": "AVRO", "definition": definition or avro()},
    )
    assert reply.status_code == 200, reply.text
    body: dict[str, Any] = reply.json()
    return body


@pytest.fixture
async def prefixed(app: FastAPI, cloud_settings: config.Settings) -> AsyncIterator[dict[str, Any]]:
    """A key that may see only the names that start with a-."""
    async with app.state.sessions.begin() as session:
        text_file = await keys.make_google(session, cloud_settings, "a-", queues="a-")
    yield json.loads(text_file)


# Creating -------------------------------------------------------------------------------------


async def test_a_schema_takes_its_id_from_the_body_name_when_the_query_has_none(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    named = await http.post(
        f"{PS}/schemas",
        headers=headers,
        json={"name": f"{PS}/schemas/byname", "type": "AVRO", "definition": avro()},
    )
    assert named.status_code == 200
    assert named.json()["name"] == "projects/p1/schemas/byname"
    anonymous = await http.post(
        f"{PS}/schemas", headers=headers, json={"type": "AVRO", "definition": avro()}
    )
    assert anonymous.status_code == 400
    assert "schemaId is needed" in anonymous.json()["error"]["message"]


async def test_a_schema_type_is_a_listed_name_or_its_number(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    by_number = await http.post(
        f"{PS}/schemas?schemaId=num",
        headers=headers,
        json={"type": 2, "definition": avro()},
    )
    assert by_number.status_code == 200
    assert by_number.json()["type"] == "AVRO"
    for bad_type in (True, 9, "JSON", None):
        body: dict[str, Any] = {"definition": avro()}
        if bad_type is not None:
            body["type"] = bad_type
        refused = await http.post(f"{PS}/schemas?schemaId=bad", headers=headers, json=body)
        assert refused.status_code == 400, bad_type


async def test_a_protocol_buffer_schema_is_refused_and_nothing_is_stored(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    refused = await http.post(
        f"{PS}/schemas?schemaId=proto",
        headers=headers,
        json={"type": 1, "definition": "syntax = 'proto3';"},
    )
    assert refused.status_code == 501
    assert "not built" in refused.json()["error"]["message"]
    assert (await http.get(f"{PS}/schemas/proto", headers=headers)).status_code == 404


async def test_a_definition_over_300_kilobytes_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    huge = '"' + "x" * (300 * 1024) + '"'
    refused = await http.post(
        f"{PS}/schemas?schemaId=huge", headers=headers, json={"type": "AVRO", "definition": huge}
    )
    assert refused.status_code == 400
    assert "larger than 300 KB" in refused.json()["error"]["message"]


# Revisions ------------------------------------------------------------------------------------


async def test_a_commit_without_a_type_keeps_the_type_and_a_different_type_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await make_schema(http, headers, "user")
    kept = await http.post(
        f"{PS}/schemas/user:commit",
        headers=headers,
        json={"schema": {"definition": avro("v2")}},
    )
    assert kept.status_code == 200
    assert kept.json()["type"] == "AVRO"
    other = await http.post(
        f"{PS}/schemas/user:commit",
        headers=headers,
        json={"schema": {"type": 1, "definition": "syntax = 'proto3';"}},
    )
    assert other.status_code == 400
    assert "cannot change" in other.json()["error"]["message"]
    not_object = await http.post(
        f"{PS}/schemas/user:commit", headers=headers, json={"schema": "text"}
    )
    assert not_object.status_code == 400
    assert "must be an object" in not_object.json()["error"]["message"]


async def test_a_schema_keeps_at_most_twenty_revisions(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await make_schema(http, headers, "user")
    for number in range(1, 20):
        reply = await http.post(
            f"{PS}/schemas/user:commit",
            headers=headers,
            json={"schema": {"type": "AVRO", "definition": avro(f"rev{number}")}},
        )
        assert reply.status_code == 200
    full = await http.post(
        f"{PS}/schemas/user:commit",
        headers=headers,
        json={"schema": {"type": "AVRO", "definition": avro("too many")}},
    )
    assert full.status_code == 400
    assert full.json()["error"]["status"] == "FAILED_PRECONDITION"
    assert "at most 20 revisions" in full.json()["error"]["message"]
    listed = await http.get(f"{PS}/schemas/user:listRevisions", headers=headers)
    assert len(listed.json()["schemas"]) == 20


async def test_a_revision_is_deleted_only_when_another_one_is_kept(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await make_schema(http, headers, "user")
    only = made["revisionId"]
    last_one = await http.delete(
        f"{PS}/schemas/user:deleteRevision?revisionId={only}", headers=headers
    )
    assert last_one.status_code == 400
    assert "at least one revision" in last_one.json()["error"]["message"]
    unknown = await http.delete(
        f"{PS}/schemas/user:deleteRevision?revisionId=nothere", headers=headers
    )
    assert unknown.status_code == 404
    second = await http.post(
        f"{PS}/schemas/user:commit",
        headers=headers,
        json={"schema": {"type": "AVRO", "definition": avro("v2")}},
    )
    assert second.status_code == 200
    gone = await http.delete(f"{PS}/schemas/user:deleteRevision?revisionId={only}", headers=headers)
    assert gone.status_code == 200
    revisions = (await http.get(f"{PS}/schemas/user:listRevisions", headers=headers)).json()
    assert [item["revisionId"] for item in revisions["schemas"]] == [second.json()["revisionId"]]


async def test_schemas_are_listed_in_pages(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    for sid in ("alpha", "bravo", "charlie"):
        await make_schema(http, headers, sid)
    first = (await http.get(f"{PS}/schemas?pageSize=2", headers=headers)).json()
    assert [item["name"] for item in first["schemas"]] == [
        "projects/p1/schemas/alpha",
        "projects/p1/schemas/bravo",
    ]
    rest = await http.get(
        f"{PS}/schemas?pageSize=2&pageToken={first['nextPageToken']}", headers=headers
    )
    assert [item["name"] for item in rest.json()["schemas"]] == ["projects/p1/schemas/charlie"]


async def test_a_key_with_a_prefix_sees_and_uses_only_its_schemas(
    http: httpx.AsyncClient, key: dict[str, Any], prefixed: dict[str, Any]
) -> None:
    await make_schema(http, auth_for(key), "a-y")
    await make_schema(http, auth_for(key), "b-x")
    mine = auth_for(prefixed)
    assert (await http.get(f"{PS}/schemas/b-x", headers=mine)).status_code == 404
    assert (await http.get(f"{PS}/schemas/a-y", headers=mine)).status_code == 200
    listed = await http.get(f"{PS}/schemas", headers=mine)
    assert [item["name"] for item in listed.json()["schemas"]] == ["projects/p1/schemas/a-y"]


# Checks ----------------------------------------------------------------------------------------


async def test_a_schema_is_checked_alone_or_refused_with_the_reason(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    good = await http.post(
        f"{PS}/schemas:validate",
        headers=headers,
        json={"schema": {"type": "AVRO", "definition": avro()}},
    )
    assert good.status_code == 200
    bad = await http.post(
        f"{PS}/schemas:validate",
        headers=headers,
        json={"schema": {"type": "AVRO", "definition": "{not avro"}},
    )
    assert bad.status_code == 400
    assert "is not valid" in bad.json()["error"]["message"]


async def test_a_message_is_checked_against_an_inline_schema_or_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    inline = {"type": "AVRO", "definition": avro()}
    ok = await http.post(
        f"{PS}/schemas:validateMessage",
        headers=headers,
        json={
            "encoding": "JSON",
            "message": wire(b'{"id": 1, "name": "a"}'),
            "schema": inline,
        },
    )
    assert ok.status_code == 200
    wrong = await http.post(
        f"{PS}/schemas:validateMessage",
        headers=headers,
        json={"encoding": "JSON", "message": wire(b'{"id": "x"}'), "schema": inline},
    )
    assert wrong.status_code == 400
    assert "does not match the schema" in wrong.json()["error"]["message"]
    nothing = await http.post(
        f"{PS}/schemas:validateMessage",
        headers=headers,
        json={"encoding": "JSON", "message": wire(b"{}")},
    )
    assert nothing.status_code == 400
    assert "schema name or a schema" in nothing.json()["error"]["message"]


async def test_a_schema_call_that_is_not_known_is_not_found(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await make_schema(http, headers, "user")
    for method, path in (
        ("POST", f"{PS}/schemas:unknown"),
        ("POST", f"{PS}/schemas/user:unknown"),
        ("GET", f"{PS}/schemas/user/extra/more"),
    ):
        reply = await http.request(method, path, headers=headers, json={})
        assert reply.status_code == 404, path


# Topics with a schema --------------------------------------------------------------------------


async def test_a_topic_schema_settings_are_checked_before_the_topic_is_made(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await make_schema(http, headers, "user")
    first_id = made["revisionId"]
    not_object = await http.put(f"{PS}/topics/tp1", headers=headers, json={"schemaSettings": "x"})
    assert not_object.status_code == 400
    not_schema = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={"schemaSettings": {"schema": "projects/p1/topics/x", "encoding": "JSON"}},
    )
    assert not_schema.status_code == 400
    assert "is not a schema of this project" in not_schema.json()["error"]["message"]
    absent = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={"schemaSettings": {"schema": "projects/p1/schemas/none", "encoding": "JSON"}},
    )
    assert absent.status_code == 404
    no_encoding = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={"schemaSettings": {"schema": "projects/p1/schemas/user"}},
    )
    assert no_encoding.status_code == 400
    unknown_revision = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={
            "schemaSettings": {
                "schema": "projects/p1/schemas/user",
                "encoding": "JSON",
                "firstRevisionId": "nothere",
            }
        },
    )
    assert unknown_revision.status_code == 404
    made_topic = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={
            "schemaSettings": {
                "schema": "projects/p1/schemas/user",
                "encoding": "JSON",
                "firstRevisionId": first_id,
                "lastRevisionId": first_id,
            }
        },
    )
    assert made_topic.status_code == 200
    settings = made_topic.json()["schemaSettings"]
    assert settings == {
        "schema": "projects/p1/schemas/user",
        "encoding": "JSON",
        "firstRevisionId": first_id,
        "lastRevisionId": first_id,
    }


async def test_a_message_on_a_topic_whose_schema_was_deleted_is_not_found(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await make_schema(http, headers, "user")
    made = await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={
            "schemaSettings": {
                "schema": "projects/p1/schemas/user",
                "encoding": "JSON",
            }
        },
    )
    assert made.status_code == 200
    await http.delete(f"{PS}/schemas/user", headers=headers)
    reply = await publish(http, headers, "tp1", {"data": wire(b'{"id": 1, "name": "a"}')})
    assert reply.status_code == 404
    assert "Schema not found" in reply.json()["error"]["message"]


async def test_a_topic_with_a_schema_and_a_valid_message_is_published(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await make_schema(http, headers, "user")
    await http.put(
        f"{PS}/topics/tp1",
        headers=headers,
        json={
            "schemaSettings": {
                "schema": "projects/p1/schemas/user",
                "encoding": "JSON",
            }
        },
    )
    good = await publish(http, headers, "tp1", {"data": wire(b'{"id": 2, "name": "b"}')})
    assert good.status_code == 200
    assert "messageIds" in good.json()

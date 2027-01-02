"""Pub/Sub through the app's routes: filters, dead letters, retained messages and seek, snapshots,
expiry, no-wrapper pushes, and schemas. Keys are made in the test, and the background loop is not
started: expiry is run by calling the function the loop would. No call reaches a real cloud."""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from app.cloud.topics import google_subs
from app.models import CloudFeed, CloudPush

from .test_topics_google import app, auth_for, http, key, pushes, wire  # noqa: F401

PUBSUB = "/v1/projects/p1"
USER = {
    "type": "record",
    "name": "User",
    "fields": [{"name": "id", "type": "long"}, {"name": "name", "type": "string"}],
}
USER_V2 = {
    "type": "record",
    "name": "User",
    "fields": [
        {"name": "id", "type": "long"},
        {"name": "name", "type": "string"},
        {"name": "age", "type": "int", "default": 0},
    ],
}


async def topic(http: httpx.AsyncClient, headers: dict[str, str], name: str, **body: Any) -> None:
    assert (
        await http.put(f"{PUBSUB}/topics/{name}", headers=headers, json=body)
    ).status_code == 200


async def sub(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, topic_name: str, **body: Any
) -> httpx.Response:
    return await http.put(
        f"{PUBSUB}/subscriptions/{name}",
        headers=headers,
        json={"topic": f"projects/p1/topics/{topic_name}", **body},
    )


async def publish(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, *messages: dict[str, Any]
) -> httpx.Response:
    return await http.post(
        f"{PUBSUB}/topics/{name}:publish", headers=headers, json={"messages": list(messages)}
    )


async def pull(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, limit: int = 10
) -> list[dict[str, Any]]:
    reply = await http.post(
        f"{PUBSUB}/subscriptions/{name}:pull",
        headers=headers,
        json={"maxMessages": limit, "returnImmediately": True},
    )
    assert reply.status_code == 200, reply.text
    return reply.json().get("receivedMessages", [])


async def age(app: Any, name: str, seconds: float) -> None:
    """Moves a feed's last use into the past, as if it had been idle that long."""
    async with app.state.sessions.begin() as session:
        row = await session.scalar(select(CloudFeed).where(CloudFeed.name == name))
        assert row is not None
        row.settings = {**row.settings, "active": datetime.now(UTC).timestamp() - seconds}


# Filters ---------------------------------------------------------------------------------------


async def test_a_filter_sends_only_what_it_matches(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top1")
    assert (
        await sub(http, headers, "sub1", "top1", filter='attributes.k = "v"')
    ).status_code == 200
    assert (await sub(http, headers, "sub2", "top1")).status_code == 200
    published = await publish(
        http,
        headers,
        "top1",
        {"data": wire(b"a"), "attributes": {"k": "v"}},
        {"data": wire(b"b"), "attributes": {"k": "w"}},
    )
    assert published.status_code == 200
    one = await pull(http, headers, "sub1")
    assert [item["message"]["data"] for item in one] == [wire(b"a")]
    two = await pull(http, headers, "sub2")
    assert [item["message"]["data"] for item in two] == [wire(b"a"), wire(b"b")]
    # A subscription with no dead-letter policy reports no deliveries.
    assert {item["deliveryAttempt"] for item in two} == {0}


async def test_a_filter_cannot_be_changed_after_creation(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top1")
    await sub(http, headers, "sub1", "top1", filter="attributes:k")
    reply = await http.patch(
        f"{PUBSUB}/subscriptions/sub1",
        headers=headers,
        json={"subscription": {"filter": ""}, "updateMask": "filter"},
    )
    assert reply.status_code == 400
    assert "cannot be changed" in reply.json()["error"]["message"]


# Dead letters ----------------------------------------------------------------------------------


async def test_a_message_used_up_goes_to_the_dead_letter_topic(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await topic(http, headers, "dead")
    policy = {"deadLetterTopic": "projects/p1/topics/dead", "maxDeliveryAttempts": 5}
    assert (await sub(http, headers, "dlsub", "top", deadLetterPolicy=policy)).status_code == 200
    await sub(http, headers, "dsub", "dead")
    await publish(http, headers, "top", {"data": wire(b"x"), "attributes": {"k": "v"}})
    for attempt in range(1, 6):
        received = await pull(http, headers, "dlsub")
        assert [item["deliveryAttempt"] for item in received] == [attempt]
        ack_ids = [item["ackId"] for item in received]
        # A deadline of 0 makes the message ready again at once.
        await http.post(
            f"{PUBSUB}/subscriptions/dlsub:modifyAckDeadline",
            headers=headers,
            json={"ackDeadlineSeconds": 0, "ackIds": ack_ids},
        )
    # The next pull moves the message to the dead-letter topic instead of taking it.
    assert await pull(http, headers, "dlsub") == []
    forwarded = await pull(http, headers, "dsub")
    assert len(forwarded) == 1
    attributes = forwarded[0]["message"]["attributes"]
    assert attributes["CloudPubSubDeadLetterSourceSubscription"] == "dlsub"
    assert attributes["CloudPubSubDeadLetterSourceSubscriptionProject"] == "p1"
    assert attributes["CloudPubSubDeadLetterSourceDeliveryCount"] == "5"
    assert attributes["k"] == "v"
    assert "CloudPubSubDeadLetterSourceTopicPublishTime" in attributes


async def test_a_dead_letter_policy_needs_a_topic_and_a_pull_subscription(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    missing = await sub(
        http,
        headers,
        "sub1",
        "top",
        deadLetterPolicy={"deadLetterTopic": "projects/p1/topics/none"},
    )
    assert missing.status_code == 404
    await topic(http, headers, "dead")
    pushed = await sub(
        http,
        headers,
        "sub2",
        "top",
        deadLetterPolicy={"deadLetterTopic": "projects/p1/topics/dead"},
        pushConfig={"pushEndpoint": "https://hooks.example.test/in"},
    )
    assert pushed.status_code == 501
    assert "push subscriptions" in pushed.json()["error"]["message"]
    other = await sub(
        http, headers, "s3", "top", deadLetterPolicy={"deadLetterTopic": "projects/p2/topics/dead"}
    )
    assert other.status_code == 400


# Retained messages and seek to a time -----------------------------------------------------------


async def test_a_seek_to_a_past_time_brings_back_retained_messages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top", retainAckedMessages=True)
    await publish(http, headers, "top", {"data": wire(b"m1")})
    first = await pull(http, headers, "sub")
    await http.post(
        f"{PUBSUB}/subscriptions/sub:acknowledge",
        headers=headers,
        json={"ackIds": [item["ackId"] for item in first]},
    )
    assert await pull(http, headers, "sub") == []
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    seeked = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek", headers=headers, json={"time": past}
    )
    assert seeked.status_code == 200
    again = await pull(http, headers, "sub")
    assert [item["message"]["data"] for item in again] == [wire(b"m1")]


async def test_a_seek_to_a_past_time_needs_retained_messages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    reply = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek", headers=headers, json={"time": past}
    )
    assert reply.status_code == 400
    assert "retainAckedMessages" in reply.json()["error"]["message"]


async def test_a_seek_needs_exactly_one_of_snapshot_and_time(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    neither = await http.post(f"{PUBSUB}/subscriptions/sub:seek", headers=headers, json={})
    assert neither.status_code == 400
    both = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek",
        headers=headers,
        json={"time": "2020-01-01T00:00:00Z", "snapshot": "projects/p1/snapshots/x"},
    )
    assert both.status_code == 400
    bad_time = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek", headers=headers, json={"time": "yesterday"}
    )
    assert bad_time.status_code == 400


# Snapshots -------------------------------------------------------------------------------------


async def test_a_snapshot_brings_back_what_was_unacked_then(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    await publish(http, headers, "top", {"data": wire(b"m1")}, {"data": wire(b"m2")})
    made = await http.put(
        f"{PUBSUB}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    assert made.status_code == 200
    assert made.json()["topic"] == "projects/p1/topics/top"
    taken = await pull(http, headers, "sub")
    await http.post(
        f"{PUBSUB}/subscriptions/sub:acknowledge",
        headers=headers,
        json={"ackIds": [item["ackId"] for item in taken]},
    )
    # A message published after the snapshot is unacked again after the seek, too.
    await publish(http, headers, "top", {"data": wire(b"m3")})
    seeked = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/snap1"},
    )
    assert seeked.status_code == 200
    back = await pull(http, headers, "sub")
    assert sorted(item["message"]["data"] for item in back) == sorted(
        [wire(b"m1"), wire(b"m2"), wire(b"m3")]
    )


async def test_a_snapshot_lists_by_topic_and_seeks_only_on_its_topic(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await topic(http, headers, "top2")
    await sub(http, headers, "sub", "top")
    await sub(http, headers, "sub2", "top2")
    await http.put(
        f"{PUBSUB}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    await http.put(
        f"{PUBSUB}/snapshots/snap2",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub2"},
    )
    listed = await http.get(f"{PUBSUB}/topics/top/snapshots", headers=headers)
    assert listed.json() == {"snapshots": ["projects/p1/snapshots/snap1"]}
    other = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/snap2"},
    )
    assert other.status_code == 400
    unknown = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/none"},
    )
    assert unknown.status_code == 404
    wrong = await http.post(
        f"{PUBSUB}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p9/snapshots/snap1"},
    )
    assert wrong.status_code == 400


async def test_an_ended_snapshot_is_not_found_and_its_name_is_free(
    app: Any, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    body = {"subscription": "projects/p1/subscriptions/sub"}
    await http.put(f"{PUBSUB}/snapshots/snap1", headers=headers, json=body)
    async with app.state.sessions.begin() as session:
        row = await session.scalar(select(CloudFeed).where(CloudFeed.name == "snapshot:snap1"))
        assert row is not None
        row.settings = {**row.settings, "until": datetime.now(UTC).timestamp() - 1}
    assert (await http.get(f"{PUBSUB}/snapshots/snap1", headers=headers)).status_code == 404
    assert (await http.get(f"{PUBSUB}/snapshots", headers=headers)).json() == {"snapshots": []}
    again = await http.put(f"{PUBSUB}/snapshots/snap1", headers=headers, json=body)
    assert again.status_code == 200


# Expiry ----------------------------------------------------------------------------------------


async def test_an_idle_subscription_ends_and_the_loop_removes_it(
    app: Any, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "short", "top", expirationPolicy={"ttl": "86400s"})
    await sub(http, headers, "never", "top", expirationPolicy={})
    assert (await http.get(f"{PUBSUB}/subscriptions/short", headers=headers)).json()[
        "expirationPolicy"
    ] == {"ttl": "86400s"}
    await age(app, "short", 3 * 86400)
    await age(app, "never", 400 * 86400)
    assert (await http.get(f"{PUBSUB}/subscriptions/short", headers=headers)).status_code == 404
    assert (await http.get(f"{PUBSUB}/subscriptions/never", headers=headers)).status_code == 200
    listed = await http.get(f"{PUBSUB}/subscriptions", headers=headers)
    assert [item["name"] for item in listed.json()["subscriptions"]] == [
        "projects/p1/subscriptions/never"
    ]
    async with app.state.sessions.begin() as session:
        await google_subs.expire_due(session, datetime.now(UTC))
    async with app.state.sessions.begin() as session:
        names = set(await session.scalars(select(CloudFeed.name)))
    assert names == {"never"}


# No-wrapper pushes -----------------------------------------------------------------------------


async def test_a_no_wrapper_push_sends_the_data_and_its_metadata(
    app: Any, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    push_config = {
        "pushEndpoint": "https://hooks.example.test/in",
        "noWrapper": {"writeMetadata": True},
    }
    made = await sub(http, headers, "psub", "top", pushConfig=push_config)
    assert made.status_code == 200
    assert made.json()["pushConfig"]["noWrapper"] == {"writeMetadata": True}
    both = await sub(http, headers, "bad", "top", pushConfig={**push_config, "pubsubWrapper": {}})
    assert both.status_code == 400
    await publish(http, headers, "top", {"data": wire(b"hi"), "attributes": {"color": "red"}})
    async with app.state.sessions.begin() as session:
        queued = list(await session.scalars(select(CloudPush)))
    assert len(queued) == 1
    assert queued[0].body == b"hi"
    sent = queued[0].request["headers"]
    assert sent["Content-Type"] == "application/octet-stream"
    assert sent["color"] == "red"
    assert "x-goog-pubsub-message-id" in sent
    assert "x-goog-pubsub-publish-time" in sent


async def test_a_wrapped_push_keeps_its_envelope(
    app: Any, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(
        http, headers, "pwsub", "top", pushConfig={"pushEndpoint": "https://hooks.example.test/in"}
    )
    await publish(http, headers, "top", {"data": wire(b"hi")})
    async with app.state.sessions.begin() as session:
        queued = list(await session.scalars(select(CloudPush)))
    envelope = json.loads(queued[0].body)
    assert base64.b64decode(envelope["message"]["data"]) == b"hi"
    assert envelope["subscription"] == "projects/p1/subscriptions/pwsub"


# Schemas ---------------------------------------------------------------------------------------


async def test_a_schema_is_made_read_and_listed(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await http.post(
        f"{PUBSUB}/schemas?schemaId=user",
        headers=headers,
        json={"type": "AVRO", "definition": json.dumps(USER)},
    )
    assert made.status_code == 200
    assert made.json()["name"] == "projects/p1/schemas/user"
    assert made.json()["type"] == "AVRO"
    again = await http.post(
        f"{PUBSUB}/schemas?schemaId=user",
        headers=headers,
        json={"type": "AVRO", "definition": json.dumps(USER)},
    )
    assert again.status_code == 409
    assert (await http.get(f"{PUBSUB}/schemas/user", headers=headers)).status_code == 200
    listed = await http.get(f"{PUBSUB}/schemas", headers=headers)
    assert [item["name"] for item in listed.json()["schemas"]] == ["projects/p1/schemas/user"]
    # Schema rows are not topics.
    assert (await http.get(f"{PUBSUB}/topics", headers=headers)).json() == {"topics": []}


async def test_a_protocol_buffer_or_a_bad_avro_schema_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    proto = await http.post(
        f"{PUBSUB}/schemas?schemaId=proto",
        headers=headers,
        json={"type": "PROTOCOL_BUFFER", "definition": "message M {}"},
    )
    assert proto.status_code == 501
    assert "compiler" in proto.json()["error"]["message"]
    bad = await http.post(
        f"{PUBSUB}/schemas?schemaId=bad",
        headers=headers,
        json={"type": "AVRO", "definition": '{"type": "Nope"}'},
    )
    assert bad.status_code == 400
    untyped = await http.post(
        f"{PUBSUB}/schemas?schemaId=untyped", headers=headers, json={"definition": "{}"}
    )
    assert untyped.status_code == 400
    no_id = await http.post(
        f"{PUBSUB}/schemas", headers=headers, json={"type": "AVRO", "definition": "{}"}
    )
    assert no_id.status_code == 400


async def test_a_schema_message_is_validated_in_json_and_binary(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.post(
        f"{PUBSUB}/schemas?schemaId=user",
        headers=headers,
        json={"type": "AVRO", "definition": json.dumps(USER)},
    )
    url = f"{PUBSUB}/schemas:validateMessage"
    ok = await http.post(
        url,
        headers=headers,
        json={
            "name": "projects/p1/schemas/user",
            "encoding": "JSON",
            "message": wire(b'{"id": 1, "name": "a"}'),
        },
    )
    assert ok.status_code == 200
    wrong = await http.post(
        url,
        headers=headers,
        json={
            "name": "projects/p1/schemas/user",
            "encoding": 1,
            "message": wire(b'{"id": "x", "name": "a"}'),
        },
    )
    assert wrong.status_code == 400
    binary = await http.post(
        url,
        headers=headers,
        json={
            "name": "projects/p1/schemas/user",
            "encoding": "BINARY",
            "message": wire(b"\x02\x02a"),
        },
    )
    assert binary.status_code == 200
    no_encoding = await http.post(
        url,
        headers=headers,
        json={"name": "projects/p1/schemas/user", "message": wire(b"")},
    )
    assert no_encoding.status_code == 400
    inline = await http.post(
        url,
        headers=headers,
        json={
            "schema": {"type": "AVRO", "definition": json.dumps(USER)},
            "encoding": "JSON",
            "message": wire(b"{}"),
        },
    )
    assert inline.status_code == 400
    neither = await http.post(url, headers=headers, json={"encoding": "JSON"})
    assert neither.status_code == 400


async def test_schema_revisions_commit_rollback_and_delete(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    base = f"{PUBSUB}/schemas/user"
    await http.post(
        f"{PUBSUB}/schemas?schemaId=user",
        headers=headers,
        json={"type": "AVRO", "definition": json.dumps(USER)},
    )
    first = (await http.get(f"{base}:listRevisions", headers=headers)).json()["schemas"][0][
        "revisionId"
    ]
    committed = await http.post(
        f"{base}:commit",
        headers=headers,
        json={"schema": {"type": "AVRO", "definition": json.dumps(USER_V2)}},
    )
    assert committed.status_code == 200
    assert committed.json()["revisionId"] != first
    mixed = await http.post(
        f"{base}:commit",
        headers=headers,
        json={"schema": {"type": "PROTOCOL_BUFFER", "definition": "x"}},
    )
    assert mixed.status_code == 400
    rolled = await http.post(f"{base}:rollback", headers=headers, json={"revisionId": first})
    assert rolled.status_code == 200
    assert rolled.json()["definition"] == json.dumps(USER)
    unknown = await http.post(f"{base}:rollback", headers=headers, json={"revisionId": "nope"})
    assert unknown.status_code == 404
    revisions = (await http.get(f"{base}:listRevisions", headers=headers)).json()["schemas"]
    assert len(revisions) == 3
    newest = revisions[-1]["revisionId"]
    gone = await http.delete(f"{base}:deleteRevision?revisionId={newest}", headers=headers)
    assert gone.status_code == 200
    missing = await http.delete(f"{base}:deleteRevision?revisionId=nope", headers=headers)
    assert missing.status_code == 404
    assert (await http.delete(base, headers=headers)).status_code == 200
    assert (await http.get(base, headers=headers)).status_code == 404


async def test_a_topic_with_a_schema_refuses_a_message_that_does_not_match(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.post(
        f"{PUBSUB}/schemas?schemaId=user",
        headers=headers,
        json={"type": "AVRO", "definition": json.dumps(USER)},
    )
    set_up = await http.put(
        f"{PUBSUB}/topics/vtop",
        headers=headers,
        json={"schemaSettings": {"schema": "projects/p1/schemas/user", "encoding": "JSON"}},
    )
    assert set_up.status_code == 200
    assert set_up.json()["schemaSettings"] == {
        "schema": "projects/p1/schemas/user",
        "encoding": "JSON",
    }
    await sub(http, headers, "vsub", "vtop")
    refused = await publish(
        http, headers, "vtop", {"data": wire(b'{"id": 1, "name": "a"}')}, {"data": wire(b"nope")}
    )
    assert refused.status_code == 400
    assert await pull(http, headers, "vsub") == []
    accepted = await publish(http, headers, "vtop", {"data": wire(b'{"id": 2, "name": "b"}')})
    assert accepted.status_code == 200
    assert len(await pull(http, headers, "vsub")) == 1
    unknown_rev = await http.put(
        f"{PUBSUB}/topics/wtop",
        headers=headers,
        json={
            "schemaSettings": {
                "schema": "projects/p1/schemas/user",
                "encoding": "JSON",
                "firstRevisionId": "nope",
            }
        },
    )
    assert unknown_rev.status_code == 404
    no_schema = await http.put(
        f"{PUBSUB}/topics/ztop",
        headers=headers,
        json={"schemaSettings": {"schema": "projects/p1/schemas/none", "encoding": "JSON"}},
    )
    assert no_schema.status_code == 404
    unset = await http.patch(
        f"{PUBSUB}/topics/vtop",
        headers=headers,
        json={"topic": {}, "updateMask": "schemaSettings"},
    )
    assert "schemaSettings" not in unset.json()

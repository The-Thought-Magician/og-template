"""Pub/Sub topics, publish, snapshots and the routes that refuse: checked through the app's routes.
Each test names what must hold. Keys are made in the test, the background loop is not started,
and expiry is run by calling the function the loop would. No call reaches a real cloud.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.topics import google_snaps, google_values
from app.models import CloudFeed, CloudFeedMessage, CloudPush

from .test_topics_google import app, auth_for, http, key, pushes, wire  # noqa: F401
from .test_topics_google_pubsub import age, publish, pull, sub, topic

PS = "/v1/projects/p1"
TASKS_AT = "/v2/projects/p1/locations/us-east-1"
TASKS_AUDIENCE = "https://cloudtasks.googleapis.com/"
PUSH = {"pushEndpoint": "https://hooks.example.test/in"}


# Topics ------------------------------------------------------------------------------------------


async def test_a_topic_keeps_its_retention_when_made_and_when_patched(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await http.put(
        f"{PS}/topics/top",
        headers=headers,
        json={"messageRetentionDuration": "3600s"},
    )
    assert made.json()["messageRetentionDuration"] == "3600s"
    patched = await http.patch(
        f"{PS}/topics/top",
        headers=headers,
        json={
            "updateMask": "messageRetentionDuration",
            "topic": {"messageRetentionDuration": "7200s"},
        },
    )
    assert patched.json()["messageRetentionDuration"] == "7200s"
    assert (await http.get(f"{PS}/topics/top", headers=headers)).json()[
        "messageRetentionDuration"
    ] == "7200s"


async def test_a_retention_outside_the_allowed_span_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    too_short = await http.put(
        f"{PS}/topics/top", headers=headers, json={"messageRetentionDuration": "5s"}
    )
    assert too_short.status_code == 400
    assert (await http.get(f"{PS}/topics/top", headers=headers)).status_code == 404


async def test_a_topic_patch_refuses_what_is_not_built_and_what_cannot_change(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    not_built = await http.patch(
        f"{PS}/topics/top",
        headers=headers,
        json={"updateMask": "kmsKeyName", "topic": {"kmsKeyName": "k"}},
    )
    assert not_built.status_code == 501
    assert "not built" in not_built.json()["error"]["message"]
    fixed = await http.patch(
        f"{PS}/topics/top", headers=headers, json={"updateMask": "name", "topic": {"name": "x"}}
    )
    assert fixed.status_code == 400
    assert "cannot be changed" in fixed.json()["error"]["message"]


async def test_topics_are_listed_in_pages_with_a_token(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for name in ("alpha", "bravo", "charlie"):
        await topic(http, headers, name)
    first = (await http.get(f"{PS}/topics?pageSize=2", headers=headers)).json()
    assert [item["name"] for item in first["topics"]] == [
        "projects/p1/topics/alpha",
        "projects/p1/topics/bravo",
    ]
    second = (
        await http.get(
            f"{PS}/topics?pageSize=2&pageToken={first['nextPageToken']}", headers=headers
        )
    ).json()
    assert [item["name"] for item in second["topics"]] == ["projects/p1/topics/charlie"]
    assert "nextPageToken" not in second


async def test_a_topic_lists_its_subscriptions_in_pages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    for name in ("sub1", "sub2", "sub3"):
        await sub(http, headers, name, "top")
    first = (await http.get(f"{PS}/topics/top/subscriptions?pageSize=2", headers=headers)).json()
    assert first["subscriptions"] == [
        "projects/p1/subscriptions/sub1",
        "projects/p1/subscriptions/sub2",
    ]
    rest = await http.get(
        f"{PS}/topics/top/subscriptions?pageSize=2&pageToken={first['nextPageToken']}",
        headers=headers,
    )
    assert rest.json() == {"subscriptions": ["projects/p1/subscriptions/sub3"]}


async def test_a_topic_lists_its_snapshots_in_pages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    body = {"subscription": "projects/p1/subscriptions/sub"}
    for name in ("snap1", "snap2", "snap3"):
        assert (
            await http.put(f"{PS}/snapshots/{name}", headers=headers, json=body)
        ).status_code == 200
    first = (await http.get(f"{PS}/topics/top/snapshots?pageSize=2", headers=headers)).json()
    assert first["snapshots"] == ["projects/p1/snapshots/snap1", "projects/p1/snapshots/snap2"]
    rest = await http.get(
        f"{PS}/topics/top/snapshots?pageSize=2&pageToken={first['nextPageToken']}", headers=headers
    )
    assert rest.json() == {"snapshots": ["projects/p1/snapshots/snap3"]}


# Publish -----------------------------------------------------------------------------------------


async def test_a_publish_needs_between_one_and_a_thousand_messages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    none = await publish(http, headers, "top")
    assert none.status_code == 400
    many = [{"data": wire(b"x")}] * (google_values.PUBLISH_MAX + 1)
    too_many = await http.post(f"{PS}/topics/top:publish", headers=headers, json={"messages": many})
    assert too_many.status_code == 400


async def test_each_message_of_a_publish_is_an_object_without_server_ids(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    not_object = await http.post(
        f"{PS}/topics/top:publish", headers=headers, json={"messages": ["words"]}
    )
    assert not_object.status_code == 400
    with_id = await publish(http, headers, "top", {"data": wire(b"a"), "messageId": "7"})
    assert with_id.status_code == 400
    empty = await publish(http, headers, "top", {"attributes": {}})
    assert empty.status_code == 400
    assert "needs data or attributes" in empty.json()["error"]["message"]


async def test_a_publish_keeps_one_ordering_key_and_the_pull_shows_it(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    mixed = await publish(
        http,
        headers,
        "top",
        {"data": wire(b"a"), "orderingKey": "k1"},
        {"data": wire(b"b"), "orderingKey": "k2"},
    )
    assert mixed.status_code == 400
    same = await publish(
        http,
        headers,
        "top",
        {"data": wire(b"a"), "orderingKey": "k1"},
        {"data": wire(b"b"), "orderingKey": "k1"},
    )
    assert same.status_code == 200
    received = await pull(http, headers, "sub")
    assert [item["message"]["orderingKey"] for item in received] == ["k1", "k1"]


async def test_a_blank_ordering_key_is_no_key(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    await publish(http, headers, "top", {"data": wire(b"a"), "orderingKey": ""})
    received = await pull(http, headers, "sub")
    assert "orderingKey" not in received[0]["message"]


async def test_a_publish_refuses_more_data_than_the_limit(
    monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    monkeypatch.setattr(google_values, "DATA_MAX", 4)
    headers = auth_for(key)
    await topic(http, headers, "top")
    over = await publish(http, headers, "top", {"data": wire(b"abc")}, {"data": wire(b"de")})
    assert over.status_code == 400
    assert "larger than 10 MB" in over.json()["error"]["message"]


async def test_a_pulled_message_without_data_shows_only_its_attributes(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    await publish(http, headers, "top", {"attributes": {"color": "red"}})
    received = await pull(http, headers, "sub")
    message = received[0]["message"]
    assert "data" not in message
    assert message["attributes"] == {"color": "red"}


async def test_a_detached_or_idle_subscription_gets_no_messages(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "det", "top")
    await sub(http, headers, "idle", "top", expirationPolicy={"ttl": "86400s"})
    detached = await http.post(f"{PS}/subscriptions/det:detach", headers=headers, json={})
    assert detached.status_code == 200
    # A detached subscription takes no pull, and the idle one is ended: neither gets a message.
    await age(app, "idle", 3 * 86400)
    await publish(http, headers, "top", {"data": wire(b"later")})
    async with app.state.sessions.begin() as session:
        rows = list(await session.scalars(select(CloudFeedMessage)))
    assert rows == []


# Pushes ------------------------------------------------------------------------------------------


async def test_a_no_wrapper_push_without_metadata_sends_only_the_data(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    config = {"pushEndpoint": "https://hooks.example.test/in", "noWrapper": {}}
    await sub(http, headers, "psub", "top", pushConfig=config)
    await publish(http, headers, "top", {"data": wire(b"raw"), "attributes": {"k": "v"}})
    async with app.state.sessions.begin() as session:
        queued = list(await session.scalars(select(CloudPush)))
    assert [row.body for row in queued] == [b"raw"]
    assert queued[0].request["headers"] == {"Content-Type": "application/octet-stream"}


async def test_metadata_headers_skip_reserved_unsafe_and_non_ascii_names_and_values(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    config = {"pushEndpoint": "https://hooks.example.test/in", "noWrapper": {"writeMetadata": True}}
    await sub(http, headers, "psub", "top", pushConfig=config)
    attributes = {
        "host": "evil",
        "x-ok": "1",
        "bad name": "2",
        "color": "caf\u00e9",
        "line": "a\nb",
    }
    await publish(
        http,
        headers,
        "top",
        {"data": wire(b"hi"), "attributes": attributes, "orderingKey": "k1"},
    )
    async with app.state.sessions.begin() as session:
        queued = list(await session.scalars(select(CloudPush)))
    sent = queued[0].request["headers"]
    assert sent["x-ok"] == "1"
    assert sent["x-goog-pubsub-ordering-key"] == "k1"
    assert sent.get("host") != "evil"
    assert "bad name" not in sent
    assert "color" not in sent
    assert "line" not in sent


async def test_a_wrapped_push_omits_data_and_key_when_the_message_has_none(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "psub", "top", pushConfig=PUSH)
    await publish(http, headers, "top", {"attributes": {"k": "v"}})
    await publish(http, headers, "top", {"data": wire(b"d"), "orderingKey": "o1"})
    async with app.state.sessions.begin() as session:
        queued = list(await session.scalars(select(CloudPush).order_by(CloudPush.id)))
    first, second = (json.loads(row.body)["message"] for row in queued)
    assert "data" not in first
    assert first["attributes"] == {"k": "v"}
    assert second["orderingKey"] == "o1"
    assert json.loads(queued[0].body)["subscription"] == "projects/p1/subscriptions/psub"


async def test_a_push_address_with_a_login_is_refused_when_the_subscription_is_made(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    made = await sub(
        http,
        headers,
        "psub",
        "top",
        pushConfig={"pushEndpoint": "https://user:secret@hooks.example.test/in"},
    )
    assert made.status_code == 400
    assert "login" in made.json()["error"]["message"] or "user" in made.json()["error"]["message"]


async def test_a_push_address_the_sender_would_not_call_is_refused_at_publish(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "psub", "top", pushConfig=PUSH)
    async with app.state.sessions.begin() as session:
        row = await session.scalar(select(CloudFeed).where(CloudFeed.name == "psub"))
        assert row is not None
        row.settings = {
            **row.settings,
            "push": {**row.settings["push"], "url": "ftp://hooks.example.test/in"},
        }
    refused = await publish(http, headers, "top", {"data": wire(b"x")})
    assert refused.status_code == 400
    assert refused.json()["error"]["status"] == "INVALID_ARGUMENT"
    async with app.state.sessions.begin() as session:
        assert list(await session.scalars(select(CloudPush))) == []


# Pulled messages --------------------------------------------------------------------------------


# Snapshots ---------------------------------------------------------------------------------------


async def test_a_snapshot_must_name_a_subscription_of_this_project(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    other = await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/other/subscriptions/sub"},
    )
    assert other.status_code == 400
    assert "of this project" in other.json()["error"]["message"]


async def test_a_snapshot_keeps_its_labels_and_they_can_be_patched(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    made = await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub", "labels": {"a": "b"}},
    )
    assert made.json()["labels"] == {"a": "b"}
    patched = await http.patch(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"updateMask": "labels", "snapshot": {"labels": {"c": "d"}}},
    )
    assert patched.json()["labels"] == {"c": "d"}
    assert (await http.get(f"{PS}/snapshots/snap1", headers=headers)).json()["labels"] == {"c": "d"}


async def test_a_snapshot_patch_changes_labels_only_and_needs_a_snapshot(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    other_field = await http.patch(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"updateMask": "expireTime", "snapshot": {"expireTime": "2030-01-01T00:00:00Z"}},
    )
    assert other_field.status_code == 400
    missing = await http.patch(
        f"{PS}/snapshots/none", headers=headers, json={"updateMask": "labels", "snapshot": {}}
    )
    assert missing.status_code == 404


async def test_a_live_snapshot_cannot_be_made_again(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    body = {"subscription": "projects/p1/subscriptions/sub"}
    assert (await http.put(f"{PS}/snapshots/snap1", headers=headers, json=body)).status_code == 200
    again = await http.put(f"{PS}/snapshots/snap1", headers=headers, json=body)
    assert again.status_code == 409
    assert again.json()["error"]["status"] == "ALREADY_EXISTS"


async def test_a_backlog_that_expires_within_an_hour_cannot_be_snapshotted(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    await publish(http, headers, "top", {"data": wire(b"old")})
    old = datetime.now(UTC) - timedelta(days=6, hours=23, minutes=30)
    async with app.state.sessions.begin() as session:
        for row in await session.scalars(select(CloudFeedMessage)):
            row.sent_at = old
    refused = await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    assert refused.status_code == 400
    assert "too old" in refused.json()["error"]["message"]


async def test_snapshots_are_listed_in_pages(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    body = {"subscription": "projects/p1/subscriptions/sub"}
    for name in ("snap1", "snap2", "snap3"):
        await http.put(f"{PS}/snapshots/{name}", headers=headers, json=body)
    first = (await http.get(f"{PS}/snapshots?pageSize=2", headers=headers)).json()
    assert [item["name"] for item in first["snapshots"]] == [
        "projects/p1/snapshots/snap1",
        "projects/p1/snapshots/snap2",
    ]
    assert first["snapshots"][0]["topic"] == "projects/p1/topics/top"
    rest = await http.get(
        f"{PS}/snapshots?pageSize=2&pageToken={first['nextPageToken']}", headers=headers
    )
    assert [item["name"] for item in rest.json()["snapshots"]] == ["projects/p1/snapshots/snap3"]


async def test_an_expired_snapshot_is_removed_by_the_loop_and_a_live_one_stays(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top")
    body = {"subscription": "projects/p1/subscriptions/sub"}
    await http.put(f"{PS}/snapshots/snap1", headers=headers, json=body)
    await http.put(f"{PS}/snapshots/snap2", headers=headers, json=body)
    async with app.state.sessions.begin() as session:
        row = await session.scalar(select(CloudFeed).where(CloudFeed.name == "snapshot:snap1"))
        assert row is not None
        row.settings = {**row.settings, "until": datetime.now(UTC).timestamp() - 1}
    async with app.state.sessions.begin() as session:
        await google_snaps.expire_snapshots(session, datetime.now(UTC))
    async with app.state.sessions.begin() as session:
        names = set(await session.scalars(select(CloudFeed.name)))
    assert "snapshot:snap1" not in names
    assert "snapshot:snap2" in names


async def test_a_seek_back_to_a_snapshot_drops_a_message_that_was_acked_after_it_was_sent(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top", retainAckedMessages=True)
    await publish(http, headers, "top", {"data": wire(b"early")})
    received = await pull(http, headers, "sub")
    ack = await http.post(
        f"{PS}/subscriptions/sub:acknowledge",
        headers=headers,
        json={"ackIds": [received[0]["ackId"]]},
    )
    assert ack.status_code == 200
    await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    back = await http.post(f"{PS}/subscriptions/sub:seek", headers=headers, json={"time": past})
    assert back.status_code == 200
    again = await http.post(
        f"{PS}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/snap1"},
    )
    assert again.status_code == 200
    assert await pull(http, headers, "sub") == []


async def test_a_seek_to_a_snapshot_keeps_a_message_held_at_both_times(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top", retainAckedMessages=True)
    await publish(http, headers, "top", {"data": wire(b"held")})
    await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    back = await http.post(
        f"{PS}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/snap1"},
    )
    assert back.status_code == 200
    received = await pull(http, headers, "sub")
    assert [item["message"]["data"] for item in received] == [wire(b"held")]


# Routes that refuse -----------------------------------------------------------------------------


async def test_a_pubsub_collection_answers_only_get(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for path in ("topics", "snapshots"):
        reply = await http.post(f"{PS}/{path}", headers=headers, json={})
        assert reply.status_code == 404


async def test_a_pubsub_call_that_is_not_in_the_table_is_not_known(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    reply = await http.delete(f"{PS}/topics/top:publish", headers=headers)
    assert reply.status_code == 404
    assert reply.json()["error"]["status"] == "NOT_FOUND"


async def test_a_tasks_location_list_answers_only_get(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS_AUDIENCE)
    reply = await http.post("/v2/projects/p1/locations", headers=headers, json={})
    assert reply.status_code == 404


async def test_a_tasks_location_unknown_resource_is_not_known(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS_AUDIENCE)
    reply = await http.get(f"{TASKS_AT}/widgets", headers=headers)
    assert reply.status_code == 404


async def test_a_tasks_cmek_config_and_policies_are_refused_as_not_built(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS_AUDIENCE)
    cmek = await http.get(f"{TASKS_AT}/cmekConfig", headers=headers)
    assert cmek.status_code == 501
    assert "Customer keys are not built" in cmek.json()["error"]["message"]
    policy = await http.post(f"{TASKS_AT}/queues/q1:getIamPolicy", headers=headers, json={})
    assert policy.status_code == 501
    assert "not built" in policy.json()["error"]["message"]


async def test_a_tasks_queue_call_outside_the_table_is_not_known(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS_AUDIENCE)
    reply = await http.delete(f"{TASKS_AT}/queues/q1/tasks", headers=headers)
    assert reply.status_code == 404


async def test_a_seek_to_a_snapshot_keeps_a_message_acked_before_it(
    app: FastAPI, http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub", "top", retainAckedMessages=True)
    await publish(http, headers, "top", {"data": wire(b"done")})
    received = await pull(http, headers, "sub")
    await http.post(
        f"{PS}/subscriptions/sub:acknowledge",
        headers=headers,
        json={"ackIds": [received[0]["ackId"]]},
    )
    await http.put(
        f"{PS}/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub"},
    )
    back = await http.post(
        f"{PS}/subscriptions/sub:seek",
        headers=headers,
        json={"snapshot": "projects/p1/snapshots/snap1"},
    )
    assert back.status_code == 200
    assert await pull(http, headers, "sub") == []
    async with app.state.sessions.begin() as session:
        kept = list(await session.scalars(select(CloudFeedMessage)))
    assert len(kept) == 1
    assert kept[0].acked_at is not None

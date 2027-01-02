"""Pub/Sub subscriptions through the app's routes: each setting is made, read back, changed and
removed, and each refusal is checked by its sentence. A pull of a subscription with messages
answers at once, and a dead-letter topic that is gone does not stop a pull."""

from typing import Any

import httpx
import pytest

from .test_topics_google import app, auth_for, http, key, pushes, wire  # noqa: F401
from .test_topics_google_pubsub import publish, pull, sub, topic

PS = "/v1/projects/p1"
HOOK = {"pushEndpoint": "https://hooks.example.test/in"}


def name_of(sub_json: dict[str, Any]) -> str:
    return str(sub_json["name"]).rsplit("/", 1)[-1]


async def get_sub(http: httpx.AsyncClient, headers: dict[str, str], name: str) -> dict[str, Any]:
    reply = await http.get(f"{PS}/subscriptions/{name}", headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()


def refusal(reply: httpx.Response) -> str:
    return str(reply.json()["error"]["message"])


# Settings made and read back -----------------------------------------------------------------


async def test_a_subscription_keeps_its_retry_policy_and_labels(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    made = await sub(
        http,
        headers,
        "sub1",
        "top",
        retryPolicy={"minimumBackoff": "20s", "maximumBackoff": "300s"},
        labels={"env": "test"},
    )
    assert made.status_code == 200, made.text
    read = await get_sub(http, headers, "sub1")
    assert read["retryPolicy"] == {"minimumBackoff": "20s", "maximumBackoff": "300s"}
    assert read["labels"] == {"env": "test"}


async def test_an_ack_deadline_under_ten_seconds_is_ten_and_a_patch_sets_it(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top", ackDeadlineSeconds=5)
    assert (await get_sub(http, headers, "sub1"))["ackDeadlineSeconds"] == 10
    patched = await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={"updateMask": "ackDeadlineSeconds", "subscription": {"ackDeadlineSeconds": 120}},
    )
    assert patched.status_code == 200, patched.text
    assert (await get_sub(http, headers, "sub1"))["ackDeadlineSeconds"] == 120


async def test_retention_is_set_and_goes_back_to_a_week_when_cleared(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top", messageRetentionDuration="3600s")
    assert (await get_sub(http, headers, "sub1"))["messageRetentionDuration"] == "3600s"
    cleared = await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={
            "updateMask": "messageRetentionDuration",
            "subscription": {"messageRetentionDuration": None},
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert (await get_sub(http, headers, "sub1"))["messageRetentionDuration"] == "604800s"


async def test_ordering_and_exactly_once_are_flags_that_must_be_true_or_false(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(
        http,
        headers,
        "sub1",
        "top",
        enableMessageOrdering=True,
        enableExactlyOnceDelivery=True,
    )
    read = await get_sub(http, headers, "sub1")
    assert read["enableMessageOrdering"] is True
    assert read["enableExactlyOnceDelivery"] is True
    refused_flag = await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={
            "updateMask": "enableMessageOrdering",
            "subscription": {"enableMessageOrdering": "yes"},
        },
    )
    assert refused_flag.status_code == 400
    assert "must be true or false" in refusal(refused_flag)


async def test_a_dead_letter_policy_is_removed_when_sent_as_null(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await topic(http, headers, "dead")
    dead = {"deadLetterTopic": "projects/p1/topics/dead", "maxDeliveryAttempts": 5}
    await sub(http, headers, "sub1", "top", deadLetterPolicy=dead)
    assert "deadLetterPolicy" in await get_sub(http, headers, "sub1")
    await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={"updateMask": "deadLetterPolicy", "subscription": {"deadLetterPolicy": None}},
    )
    assert "deadLetterPolicy" not in await get_sub(http, headers, "sub1")


async def test_a_push_config_is_removed_when_sent_as_empty(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top", pushConfig=HOOK)
    assert "pushConfig" in await get_sub(http, headers, "sub1")
    await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={"updateMask": "pushConfig", "subscription": {"pushConfig": {}}},
    )
    assert "pushConfig" not in await get_sub(http, headers, "sub1")


# Refusals ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("push_config", "sentence"),
    [
        ("x", "pushConfig must be an object"),
        ({**HOOK, "noWrapper": {}, "pubsubWrapper": {}}, "Set one of noWrapper and pubsubWrapper"),
        ({**HOOK, "attributes": {"x-other": "v"}}, "The only push attribute is x-goog-version"),
        ({**HOOK, "attributes": {"x-goog-version": "v9"}}, "x-goog-version must be v1beta1"),
    ],
)
async def test_a_push_config_that_is_not_right_is_refused_with_its_sentence(
    http: httpx.AsyncClient, key: dict[str, Any], push_config: Any, sentence: str
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    reply = await sub(http, headers, "sub1", "top", pushConfig=push_config)
    assert reply.status_code == 400
    assert sentence in refusal(reply)


async def test_a_dead_letter_topic_of_another_project_or_not_an_object_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    other = {"deadLetterTopic": "projects/other/topics/dead", "maxDeliveryAttempts": 5}
    reply = await sub(http, headers, "sub1", "top", deadLetterPolicy=other)
    assert reply.status_code == 400
    assert "is not a topic of this project" in refusal(reply)
    not_object = await sub(http, headers, "sub2", "top", deadLetterPolicy="dead")
    assert not_object.status_code == 400
    assert "deadLetterPolicy must be an object" in refusal(not_object)


async def test_a_subscription_made_twice_or_on_a_missing_or_foreign_topic_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    again = await sub(http, headers, "sub1", "top")
    assert again.status_code == 409
    missing = await sub(http, headers, "sub2", "nope")
    assert missing.status_code == 404
    assert "Topic not found" in refusal(missing)
    foreign = await http.put(
        f"{PS}/subscriptions/sub3",
        headers=headers,
        json={"topic": "projects/other/topics/top"},
    )
    assert foreign.status_code == 400
    assert "topic must be a topic of this project" in refusal(foreign)


async def test_a_patch_that_names_a_refused_or_unchangeable_field_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    not_built = await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={"updateMask": "bigqueryConfig", "subscription": {"bigqueryConfig": {}}},
    )
    assert not_built.status_code == 501
    assert "BigQuery subscriptions are not built" in refusal(not_built)
    fixed = await http.patch(
        f"{PS}/subscriptions/sub1",
        headers=headers,
        json={"updateMask": "topic", "subscription": {"topic": "projects/p1/topics/top"}},
    )
    assert fixed.status_code == 400
    assert "topic cannot be changed" in refusal(fixed)


async def test_a_pull_of_a_push_subscription_takes_no_message(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top", pushConfig=HOOK)
    reply = await http.post(
        f"{PS}/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 1, "returnImmediately": True},
    )
    assert reply.status_code == 400
    assert "A push subscription takes no pull" in refusal(reply)


async def test_a_pull_asks_for_one_to_a_thousand_messages(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    reply = await http.post(
        f"{PS}/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 0, "returnImmediately": True},
    )
    assert reply.status_code == 400
    assert "maxMessages must be from 1 to 1000" in refusal(reply)


async def test_an_ack_needs_ids_and_each_must_be_an_id(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    empty = await http.post(
        f"{PS}/subscriptions/sub1:acknowledge", headers=headers, json={"ackIds": []}
    )
    assert empty.status_code == 400
    assert "needs at least one ack ID" in refusal(empty)
    not_id = await http.post(
        f"{PS}/subscriptions/sub1:acknowledge", headers=headers, json={"ackIds": ["not-an-id"]}
    )
    assert not_id.status_code == 400
    assert "An ack ID is not valid" in refusal(not_id)


async def test_an_ack_deadline_outside_zero_to_six_hundred_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    reply = await http.post(
        f"{PS}/subscriptions/sub1:modifyAckDeadline",
        headers=headers,
        json={"ackIds": ["00000000-0000-4000-8000-000000000000"], "ackDeadlineSeconds": 601},
    )
    assert reply.status_code == 400
    assert "ackDeadlineSeconds must be from 0 to 600" in refusal(reply)


async def test_an_ack_deadline_left_out_is_zero_so_the_message_comes_back(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    # The official client leaves out a zero field, so a missing ackDeadlineSeconds is a zero.
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    await publish(http, headers, "top", {"data": wire(b"again")})
    pulled = await http.post(
        f"{PS}/subscriptions/sub1:pull", headers=headers, json={"maxMessages": 1}
    )
    [got] = pulled.json()["receivedMessages"]
    reply = await http.post(
        f"{PS}/subscriptions/sub1:modifyAckDeadline",
        headers=headers,
        json={"ackIds": [got["ackId"]]},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json() == {}
    again = await http.post(
        f"{PS}/subscriptions/sub1:pull", headers=headers, json={"maxMessages": 1}
    )
    [back] = again.json()["receivedMessages"]
    assert back["message"]["data"] == wire(b"again")


# Lists, deletes, push changes and long pulls ---------------------------------------------------


async def test_a_subscription_list_is_paged_with_a_token(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    for name in ("sub1", "sub2", "sub3"):
        await sub(http, headers, name, "top")
    first = (await http.get(f"{PS}/subscriptions?pageSize=2", headers=headers)).json()
    assert [name_of(each) for each in first["subscriptions"]] == ["sub1", "sub2"]
    assert first["nextPageToken"] == "sub2"
    second = (
        await http.get(f"{PS}/subscriptions?pageSize=2&pageToken=sub2", headers=headers)
    ).json()
    assert [name_of(each) for each in second["subscriptions"]] == ["sub3"]
    assert "nextPageToken" not in second


async def test_a_subscription_is_deleted_and_is_then_not_found(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    deleted = await http.delete(f"{PS}/subscriptions/sub1", headers=headers)
    assert deleted.status_code == 200
    assert (await http.get(f"{PS}/subscriptions/sub1", headers=headers)).status_code == 404


async def test_a_push_config_can_be_set_on_an_existing_subscription(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    reply = await http.post(
        f"{PS}/subscriptions/sub1:modifyPushConfig",
        headers=headers,
        json={"pushConfig": HOOK},
    )
    assert reply.status_code == 200, reply.text
    assert (await get_sub(http, headers, "sub1"))["pushConfig"]["pushEndpoint"] == HOOK[
        "pushEndpoint"
    ]


async def test_a_long_pull_answers_at_once_when_a_message_is_waiting(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await sub(http, headers, "sub1", "top")
    await publish(http, headers, "top", {"data": wire(b"waiting")})
    reply = await http.post(
        f"{PS}/subscriptions/sub1:pull", headers=headers, json={"maxMessages": 10}
    )
    assert reply.status_code == 200, reply.text
    [got] = reply.json()["receivedMessages"]
    assert got["message"]["data"] == wire(b"waiting")


async def test_a_pull_still_answers_when_the_dead_letter_topic_is_gone(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await topic(http, headers, "top")
    await topic(http, headers, "dead")
    dead = {"deadLetterTopic": "projects/p1/topics/dead", "maxDeliveryAttempts": 5}
    await sub(http, headers, "sub1", "top", deadLetterPolicy=dead)
    await publish(http, headers, "top", {"data": wire(b"m1")})
    gone = await http.delete(f"{PS}/topics/dead", headers=headers)
    assert gone.status_code == 200
    assert await pull(http, headers, "sub1") != []

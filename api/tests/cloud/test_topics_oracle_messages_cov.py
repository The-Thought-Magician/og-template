"""Oracle messages, each refusal and each kind of answer: an entry that is not an object, metadata
and custom properties of the wrong kind, a dedup id on a standard queue, a FIFO dedup by its own
id or with none, and receipts that were already settled, as single calls and in batches."""

from typing import Any

from .test_topics_oracle_messages import QUEUES, get, put, queue
from .topics_oracle_support import Api, api, oracle_app  # noqa: F401

FIFO_NO_CONTENT = {"isContentBasedDedupEnabled": "FALSE", "deduplicationWindowSeconds": 300}


async def settled_receipt(api: Api, q: str) -> str:
    """A receipt that was taken and then deleted, so the queue no longer holds it."""
    await put(api, q, {"content": "gone"})
    receipt: str = (await get(api, q))[0]["receipt"]
    deleted = await api.send("DELETE", f"{QUEUES}/{q}/messages/{receipt}")
    assert deleted.status_code == 204
    return receipt


async def test_a_message_entry_and_its_metadata_must_have_the_right_shape(api: Api) -> None:
    q = await queue(api)
    not_object = await api.send("POST", f"{QUEUES}/{q}/messages", {"messages": ["text"]})
    assert not_object.status_code == 400
    assert "Each message must be an object" in not_object.text
    bad_meta = await put(api, q, {"content": "x", "metadata": "nope"})
    assert bad_meta.status_code == 400
    assert "metadata must be an object" in bad_meta.text
    bad_props = await put(
        api,
        q,
        {"content": "x", "metadata": {"channelId": "c", "customProperties": {"k": 1}}},
    )
    assert bad_props.status_code == 400
    assert "customProperties must map text to text" in bad_props.text


async def test_a_deduplication_id_is_refused_on_a_standard_queue(api: Api) -> None:
    q = await queue(api)
    refused = await put(api, q, {"content": "x", "messageDeduplicationId": "d1"})
    assert refused.status_code == 400
    assert "Deduplication is for FIFO queues only" in refused.text


async def test_a_fifo_message_dedups_by_its_own_id_and_is_not_deduped_without_one(
    api: Api,
) -> None:
    q = await queue(api, queueType="FIFO", fifoConfig=FIFO_NO_CONTENT)
    sent = await put(
        api,
        q,
        {"content": "a", "metadata": {"channelId": "c"}, "messageDeduplicationId": "same"},
        {"content": "b", "metadata": {"channelId": "c"}, "messageDeduplicationId": "same"},
        {"content": "c", "metadata": {"channelId": "c"}},
        {"content": "c", "metadata": {"channelId": "c"}},
    )
    assert sent.status_code == 200, sent.text
    first, second, third, fourth = sent.json()["messages"]
    assert second["isDeduplicated"] is True
    assert second["id"] == first["id"]
    assert third["isDeduplicated"] is False
    assert fourth["isDeduplicated"] is False
    assert fourth["id"] != third["id"]


async def test_a_receipt_that_was_settled_cannot_change_a_message(api: Api) -> None:
    q = await queue(api)
    receipt = await settled_receipt(api, q)
    changed = await api.send("PUT", f"{QUEUES}/{q}/messages/{receipt}", {"visibilityInSeconds": 0})
    assert changed.status_code == 400


async def test_a_batch_change_reports_a_settled_receipt_as_a_failure(api: Api) -> None:
    q = await queue(api)
    receipt = await settled_receipt(api, q)
    reply = await api.send(
        "POST",
        f"{QUEUES}/{q}/messages/actions/updateMessages",
        {"entries": [{"receipt": receipt, "visibilityInSeconds": 0}]},
    )
    body: dict[str, Any] = reply.json()
    assert body["clientFailures"] == 1
    assert body["entries"][0]["errorCode"] == "InvalidParameter"


async def test_a_batch_entry_that_is_not_an_object_is_refused_as_a_whole(api: Api) -> None:
    q = await queue(api)
    reply = await api.send(
        "POST",
        f"{QUEUES}/{q}/messages/actions/deleteMessages",
        {"entries": ["not an object"]},
    )
    assert reply.status_code == 400
    assert "Each entry must be an object" in reply.text


async def test_a_batch_delete_reports_a_receipt_that_is_not_one_as_a_failure(api: Api) -> None:
    q = await queue(api)
    reply = await api.send(
        "POST",
        f"{QUEUES}/{q}/messages/actions/deleteMessages",
        {"entries": [{"receipt": "!!"}]},
    )
    body: dict[str, Any] = reply.json()
    assert body["clientFailures"] == 1
    assert body["entries"][0]["errorCode"] == "InvalidParameter"

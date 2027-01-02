"""Oracle Queue's message calls over the server: put, get, receipts, batches, FIFO channels and
dedup, dead letters, consumer groups, stats, channels and the long poll."""

from typing import Any

from .topics_oracle_support import COMPARTMENT, Api, api, limited_api, oracle_app  # noqa: F401

QUEUES = "/20210201/queues"
GROUPS = "/20210201/consumerGroups"
FIFO = {"isContentBasedDedupEnabled": "TRUE", "deduplicationWindowSeconds": 300}


async def queue(api: Api, **fields: Any) -> str:
    body = {"displayName": "orders", "compartmentId": COMPARTMENT, **fields}
    response = await api.send("POST", QUEUES, body)
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


async def put(api: Api, queue_id: str, *messages: dict[str, Any]) -> Any:
    return await api.send("POST", f"{QUEUES}/{queue_id}/messages", {"messages": list(messages)})


async def get(api: Api, queue_id: str, query: str = "timeoutInSeconds=0") -> list[dict[str, Any]]:
    response = await api.send("GET", f"{QUEUES}/{queue_id}/messages", query=query)
    assert response.status_code == 200, response.text
    return list(response.json()["messages"])


async def test_a_message_is_put_taken_and_deleted(api: Api) -> None:
    q = await queue(api)
    sent = await put(api, q, {"content": "hi"})
    assert sent.status_code == 200
    assert sent.json()["messages"][0]["id"] > 0
    taken = await get(api, q, "timeoutInSeconds=0&limit=5")
    assert [message["content"] for message in taken] == ["hi"]
    assert taken[0]["deliveryCount"] == 1
    deleted = await api.send("DELETE", f"{QUEUES}/{q}/messages/{taken[0]['receipt']}")
    assert deleted.status_code == 204
    assert await get(api, q) == []


async def test_a_taken_message_is_hidden_and_a_peek_does_not_hide_it(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "p"})
    first = await get(api, q)
    assert len(first) == 1
    assert await get(api, q) == []
    # A message a get has taken stays hidden, so a peek is tried on a message nobody has taken.
    peeked = await queue(api)
    await put(api, peeked, {"content": "p"})
    peek_one = await get(api, peeked, "visibilityInSeconds=0&timeoutInSeconds=0")
    peek_two = await get(api, peeked, "visibilityInSeconds=0&timeoutInSeconds=0")
    assert peek_one[0]["id"] == peek_two[0]["id"]
    assert peek_two[0]["deliveryCount"] > peek_one[0]["deliveryCount"]
    assert len(await get(api, peeked)) == 1


async def test_only_the_latest_receipt_settles_a_message(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "r"})
    old = (await get(api, q))[0]["receipt"]
    await api.send("PUT", f"{QUEUES}/{q}/messages/{old}", {"visibilityInSeconds": 0})
    new = (await get(api, q))[0]["receipt"]
    stale = await api.send("DELETE", f"{QUEUES}/{q}/messages/{old}")
    assert stale.status_code == 400
    current = await api.send("DELETE", f"{QUEUES}/{q}/messages/{new}")
    assert current.status_code == 204


async def test_a_receipt_can_be_changed_and_a_bad_one_is_refused(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "c"})
    receipt = (await get(api, q))[0]["receipt"]
    changed = await api.send("PUT", f"{QUEUES}/{q}/messages/{receipt}", {"visibilityInSeconds": 5})
    assert changed.status_code == 200
    assert changed.json()["id"] > 0
    bad = await api.send("PUT", f"{QUEUES}/{q}/messages/!!!", {"visibilityInSeconds": 5})
    assert bad.status_code == 400
    too_big = await api.send(
        "PUT", f"{QUEUES}/{q}/messages/{receipt}", {"visibilityInSeconds": 99999}
    )
    assert too_big.status_code == 400


async def test_batches_of_receipts_report_each_entry(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "1"}, {"content": "2"})
    taken = await get(api, q, "limit=2")
    first, second = taken[0]["receipt"], taken[1]["receipt"]
    base = f"{QUEUES}/{q}/messages/actions"
    changed = await api.send(
        "POST",
        f"{base}/updateMessages",
        {
            "entries": [
                {"receipt": first, "visibilityInSeconds": 0},
                {"receipt": "!!", "visibilityInSeconds": 0},
            ]
        },
    )
    body = changed.json()
    assert body["clientFailures"] == 1
    assert body["entries"][0]["id"] > 0
    assert body["entries"][1]["errorCode"] == "InvalidParameter"
    deleted = await api.send(
        "POST",
        f"{base}/deleteMessages",
        {"entries": [{"receipt": second}, {"receipt": second}]},
    )
    out = deleted.json()
    assert out["entries"][0] == {}
    assert out["clientFailures"] == 1
    too_many = await api.send(
        "POST", f"{base}/deleteMessages", {"entries": [{"receipt": "x"}] * 21}
    )
    assert too_many.status_code == 400


async def test_a_put_is_limited_in_count_and_size(api: Api) -> None:
    q = await queue(api)
    assert (await put(api, q)).status_code == 400
    many = [{"content": "x"}] * 21
    assert (await api.send("POST", f"{QUEUES}/{q}/messages", {"messages": many})).status_code == 400
    large = {"content": "x" * (257 * 1024)}
    assert (await put(api, q, large)).status_code == 400
    part = {"content": "x" * (200 * 1024)}
    assert (await put(api, q, part, part, part)).status_code == 400


async def test_a_message_keeps_its_channel_and_properties(api: Api) -> None:
    q = await queue(api)
    meta = {"channelId": "c1", "customProperties": {"k": "v"}}
    await put(api, q, {"content": "m", "metadata": meta})
    got = await get(api, q, "channelFilter=c1&timeoutInSeconds=0")
    assert got[0]["metadata"] == meta
    channels = await api.send("GET", f"{QUEUES}/{q}/channels", query="limit=5")
    assert channels.json()["items"] == ["c1"]
    stats = await api.send("GET", f"{QUEUES}/{q}/stats", query="channelId=c1")
    assert stats.json()["queue"]["inFlightMessages"] == 1
    no_channel = await put(api, q, {"content": "n", "metadata": {"customProperties": {}}})
    assert no_channel.status_code == 400


async def test_stats_count_what_is_visible_in_flight_and_its_size(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "aaaa"}, {"content": "bb"})
    await get(api, q, "limit=1")
    stats = (await api.send("GET", f"{QUEUES}/{q}/stats")).json()
    assert stats["queue"] == {"visibleMessages": 1, "inFlightMessages": 1, "sizeInBytes": 6}
    assert stats["dlq"]["visibleMessages"] == 0


async def test_a_fifo_queue_needs_a_channel_and_dedups_within_it(api: Api) -> None:
    q = await queue(api, queueType="FIFO", fifoConfig=FIFO)
    assert (await put(api, q, {"content": "x"})).status_code == 400
    both = await put(
        api,
        q,
        {"content": "same", "metadata": {"channelId": "a"}},
        {"content": "same", "metadata": {"channelId": "a"}},
    )
    assert both.status_code == 200
    first, second = both.json()["messages"]
    assert second["isDeduplicated"] is True
    assert second["id"] == first["id"]
    assert first["sequenceNumber"] == first["id"]


async def test_a_fifo_channel_gives_one_batch_at_a_time(api: Api) -> None:
    q = await queue(api, queueType="FIFO", fifoConfig=FIFO)
    await put(
        api,
        q,
        {"content": "m1", "metadata": {"channelId": "a"}},
        {"content": "m2", "metadata": {"channelId": "a"}},
    )
    first = await get(api, q, "limit=1")
    assert [m["content"] for m in first] == ["m1"]
    busy = await api.send(
        "GET", f"{QUEUES}/{q}/messages", query="channelFilter=a&timeoutInSeconds=0"
    )
    assert busy.status_code == 409
    assert busy.json()["code"] == "ChannelBusy"
    assert await get(api, q) == []
    await api.send("DELETE", f"{QUEUES}/{q}/messages/{first[0]['receipt']}")
    second = await get(api, q)
    assert [m["content"] for m in second] == ["m2"]


async def test_a_message_used_up_goes_to_the_dead_letter_feed(api: Api) -> None:
    q = await queue(api, deadLetterQueueDeliveryCount=1)
    await put(api, q, {"content": "d"})
    assert len(await get(api, q, "visibilityInSeconds=0&timeoutInSeconds=0")) == 1
    assert len(await get(api, q, "visibilityInSeconds=0&timeoutInSeconds=0")) == 1
    assert await get(api, q, "visibilityInSeconds=0&timeoutInSeconds=0") == []
    stats = (await api.send("GET", f"{QUEUES}/{q}/stats")).json()
    assert stats["dlq"]["visibleMessages"] == 1
    purged = await api.send("POST", f"{QUEUES}/{q}/actions/purge", {"purgeType": "DLQ"})
    assert purged.status_code == 204
    assert (await api.send("GET", f"{QUEUES}/{q}/stats")).json()["dlq"]["visibleMessages"] == 0


async def test_a_consumer_group_gets_its_own_copy(api: Api) -> None:
    q = await queue(api, capabilities=[{"type": "CONSUMER_GROUPS"}])
    group = await api.send("POST", GROUPS, {"displayName": "g1", "queueId": q})
    gid = group.json()["id"]
    await put(api, q, {"content": "x"})
    via_group = await get(api, q, f"consumerGroupId={gid}&timeoutInSeconds=0")
    assert [m["content"] for m in via_group] == ["x"]
    via_queue = await get(api, q)
    assert [m["content"] for m in via_queue] == ["x"]
    stats = await api.send("GET", f"{QUEUES}/{q}/stats", query=f"consumerGroupId={gid}")
    assert stats.json()["consumerGroupId"] == gid
    unknown = await api.send(
        "GET", f"{QUEUES}/{q}/messages", query="consumerGroupId=ocid1.consumergroup.oc1..no"
    )
    assert unknown.status_code == 404


async def test_a_fifo_queue_has_no_consumer_group_reads(api: Api) -> None:
    q = await queue(api, queueType="FIFO", fifoConfig=FIFO)
    response = await api.send(
        "GET", f"{QUEUES}/{q}/messages", query="consumerGroupId=ocid1.consumergroup.oc1..x"
    )
    assert response.status_code == 400


async def test_a_long_poll_ends_empty_when_nothing_comes(api: Api) -> None:
    q = await queue(api)
    response = await api.send("GET", f"{QUEUES}/{q}/messages", query="timeoutInSeconds=1")
    assert response.status_code == 200
    assert response.json() == {"messages": []}


async def test_a_limited_key_cannot_reach_another_queue(limited_api: Api, api: Api) -> None:
    q = await queue(api)
    response = await limited_api.send("GET", f"{QUEUES}/{q}/messages")
    assert response.status_code == 404


async def test_channels_list_pages_and_filter(api: Api) -> None:
    q = await queue(api)
    for channel in ("b", "a", "c"):
        await put(api, q, {"content": channel, "metadata": {"channelId": channel}})
    page = await api.send("GET", f"{QUEUES}/{q}/channels", query="limit=2")
    assert page.json()["items"] == ["a", "b"]
    assert "opc-next-page" in page.headers
    rest = await api.send(
        "GET", f"{QUEUES}/{q}/channels", query=f"page={page.headers['opc-next-page']}"
    )
    assert rest.json()["items"] == ["c"]
    one = await api.send("GET", f"{QUEUES}/{q}/channels", query="channelFilter=b")
    assert one.json()["items"] == ["b"]

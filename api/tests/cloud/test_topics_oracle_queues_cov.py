"""Oracle queues, each refusal and each branch of the queue's settings: a FIFO config of the wrong
shape, capabilities of the wrong kind, a compartment that is not an OCID, a key that may not rename
a queue, a purge of some channels, and a queue whose dead-letter feed is already gone."""

from typing import Any

from fastapi import FastAPI
from sqlalchemy import select

from app.models import CloudFeed

from .test_topics_oracle_queues import CAPABLE, COMPARTMENT, QUEUES, make
from .topics_oracle_support import Api, api, limited_api, oracle_app  # noqa: F401

FIFO = {"isContentBasedDedupEnabled": "TRUE", "deduplicationWindowSeconds": 300}


async def test_a_fifo_config_must_be_an_object_with_the_right_values(api: Api) -> None:
    not_object = await api.send(
        "POST",
        QUEUES,
        {"displayName": "f", "compartmentId": COMPARTMENT, "queueType": "FIFO", "fifoConfig": "x"},
    )
    assert not_object.status_code == 400
    assert "fifoConfig must be an object" in not_object.text
    bad_dedup = {**FIFO, "isContentBasedDedupEnabled": "MAYBE"}
    refused = await make_fifo(api, bad_dedup)
    assert refused.status_code == 400
    assert "TRUE or FALSE" in refused.text
    two_inflight = {**FIFO, "maxInflightPerChannel": 2}
    refused = await make_fifo(api, two_inflight)
    assert refused.status_code == 400
    assert "maxInflightPerChannel must be 1" in refused.text
    no_window = await make_fifo(api, {**FIFO, "deduplicationWindowSeconds": None})
    assert no_window.status_code == 200, no_window.text
    assert no_window.json()["fifoConfig"]["deduplicationWindowSeconds"] > 0


async def make_fifo(api: Api, config: dict[str, Any]) -> Any:
    return await api.send(
        "POST",
        QUEUES,
        {
            "displayName": "fifo-x",
            "compartmentId": COMPARTMENT,
            "queueType": "FIFO",
            "fifoConfig": config,
        },
    )


async def test_capabilities_must_be_a_list_of_known_kinds_and_not_groups_on_a_fifo(
    api: Api,
) -> None:
    not_list = await api.send(
        "POST", QUEUES, {"displayName": "c1", "compartmentId": COMPARTMENT, "capabilities": "x"}
    )
    assert not_list.status_code == 400
    assert "capabilities must be a list" in not_list.text
    unknown = await api.send(
        "POST",
        QUEUES,
        {"displayName": "c2", "compartmentId": COMPARTMENT, "capabilities": [{"type": "NOPE"}]},
    )
    assert unknown.status_code == 400
    assert "capability type is not one of" in unknown.text
    fifo_groups = await api.send(
        "POST",
        QUEUES,
        {
            "displayName": "c3",
            "compartmentId": COMPARTMENT,
            "queueType": "FIFO",
            "fifoConfig": FIFO,
            "capabilities": CAPABLE,
        },
    )
    assert fifo_groups.status_code == 400
    assert "FIFO queues do not support the CONSUMER_GROUPS" in fifo_groups.text


async def test_a_queue_compartment_must_be_an_ocid(api: Api) -> None:
    refused = await api.send("POST", QUEUES, {"displayName": "c4", "compartmentId": "plain-text"})
    assert refused.status_code == 400
    assert "compartmentId must be an OCID" in refused.text


async def test_a_key_may_not_rename_a_queue_to_a_name_it_cannot_use(limited_api: Api) -> None:
    queue, _ = await make(limited_api, "app-mine")
    renamed = await limited_api.send(
        "PUT", f"{QUEUES}/{queue['id']}", {"displayName": "other-name"}
    )
    assert renamed.status_code == 404


async def test_a_queue_with_no_capabilities_can_set_an_empty_list(api: Api) -> None:
    queue, _ = await make(api, "plain-caps")
    answered = await api.send("PUT", f"{QUEUES}/{queue['id']}", {"capabilities": []})
    assert answered.status_code == 200, answered.text
    assert answered.json()["capabilities"] == []


async def test_a_queue_compartment_change_must_name_an_ocid(api: Api) -> None:
    queue, _ = await make(api, "move-me")
    refused = await api.send(
        "POST", f"{QUEUES}/{queue['id']}/actions/changeCompartment", {"compartmentId": "x"}
    )
    assert refused.status_code == 400
    assert "compartmentId must be an OCID" in refused.text


async def test_a_purge_takes_only_the_channels_it_names(api: Api) -> None:
    queue, _ = await make(api, "channels", queueType="FIFO", fifoConfig=FIFO)
    path = f"{QUEUES}/{queue['id']}/messages"
    for channel in ("a", "b"):
        sent = await api.send(
            "POST",
            path,
            {"messages": [{"content": channel, "metadata": {"channelId": channel}}]},
        )
        assert sent.status_code == 200, sent.text
    purge = f"{QUEUES}/{queue['id']}/actions/purge"
    response = await api.send("POST", purge, {"purgeType": "NORMAL", "channelIds": ["a"]})
    assert response.status_code == 204
    left = await api.send("GET", f"{QUEUES}/{queue['id']}/stats")
    assert left.json()["queue"]["visibleMessages"] == 1


async def test_a_queue_is_removed_and_a_purge_of_its_dead_letters_works_when_the_feed_is_gone(
    api: Api, oracle_app: FastAPI
) -> None:
    queue, _ = await make(api, "dlq-gone")
    async with oracle_app.state.sessions.begin() as session:
        feed = await session.scalar(select(CloudFeed).where(CloudFeed.name == queue["id"]))
        assert feed is not None
        dead = await session.get(CloudFeed, int(feed.settings["dead"]))
        assert dead is not None
        await session.delete(dead)
    purged = await api.send("POST", f"{QUEUES}/{queue['id']}/actions/purge", {"purgeType": "DLQ"})
    assert purged.status_code == 204
    removed = await api.send("DELETE", f"{QUEUES}/{queue['id']}")
    assert removed.status_code == 204
    assert (await api.send("GET", f"{QUEUES}/{queue['id']}")).status_code == 404


async def test_a_queue_is_removed_with_its_groups_when_a_group_feed_is_gone(
    api: Api, oracle_app: FastAPI
) -> None:
    queue, _ = await make(api, "group-dlq-gone", capabilities=CAPABLE)
    made = await api.send(
        "POST", "/20210201/consumerGroups", {"displayName": "G", "queueId": queue["id"]}
    )
    assert made.status_code == 200, made.text
    async with oracle_app.state.sessions.begin() as session:
        group = await session.scalar(select(CloudFeed).where(CloudFeed.name == made.json()["id"]))
        assert group is not None
        dead = await session.get(CloudFeed, int(group.settings["dead"]))
        assert dead is not None
        await session.delete(dead)
    removed = await api.send("DELETE", f"{QUEUES}/{queue['id']}")
    assert removed.status_code == 204

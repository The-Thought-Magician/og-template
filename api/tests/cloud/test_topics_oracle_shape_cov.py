"""The shared checks of Oracle's calls: a text must be text and not empty, a number must be a whole
number, a flag must be true or false, an object must be an object, a query limit must be a number,
and a key with no name prefix sees no queue and no topic."""

import httpx
from fastapi import FastAPI

from .secrets_support import rsa_pair, store_key
from .test_topics_oracle_messages import get, put, queue
from .test_topics_oracle_queues import CAPABLE, COMPARTMENT, QUEUES, make
from .topics_oracle_support import Api, api, oracle_app  # noqa: F401

TOPICS = "/20181201/topics"
GROUPS = "/20210201/consumerGroups"
NO_PREFIX = "ocid1.user.oc1..noprefix"


async def test_a_topic_name_must_be_text_and_not_empty(api: Api) -> None:
    not_text = await api.send("POST", TOPICS, {"name": 5, "compartmentId": COMPARTMENT})
    assert not_text.status_code == 400
    assert "name must be a string" in not_text.text
    empty = await api.send("POST", TOPICS, {"name": "", "compartmentId": COMPARTMENT})
    assert empty.status_code == 400
    assert "name must not be empty" in empty.text


async def test_a_dead_letter_count_must_be_a_whole_number_not_a_text(api: Api) -> None:
    refused = await api.send(
        "POST",
        QUEUES,
        {
            "displayName": "numbers",
            "compartmentId": COMPARTMENT,
            "deadLetterQueueDeliveryCount": "5",
        },
    )
    assert refused.status_code == 400
    assert "deadLetterQueueDeliveryCount must be a whole number" in refused.text


async def test_a_visibility_change_on_a_message_needs_its_seconds(api: Api) -> None:
    q = await queue(api)
    await put(api, q, {"content": "m"})
    receipt = (await get(api, q))[0]["receipt"]
    missing = await api.send("PUT", f"{QUEUES}/{q}/messages/{receipt}", {})
    assert missing.status_code == 400
    assert "visibilityInSeconds is required" in missing.text


async def test_a_query_limit_that_is_not_a_number_is_refused(api: Api) -> None:
    refused = await api.send("GET", TOPICS, query="limit=many")
    assert refused.status_code == 400
    assert "limit must be a whole number" in refused.text


async def test_a_consumer_group_flag_must_be_true_or_false(api: Api) -> None:
    queue_row, _ = await make(api, "flags", capabilities=CAPABLE)
    refused = await api.send(
        "POST", GROUPS, {"displayName": "F", "queueId": queue_row["id"], "isEnabled": "yes"}
    )
    assert refused.status_code == 400
    assert "isEnabled must be true or false" in refused.text


async def test_a_consumer_group_tags_must_be_an_object(api: Api) -> None:
    queue_row, _ = await make(api, "tagged", capabilities=CAPABLE)
    made = await api.send("POST", GROUPS, {"displayName": "T", "queueId": queue_row["id"]})
    assert made.status_code == 200, made.text
    refused = await api.send(
        "PUT", f"{GROUPS}/{made.json()['id']}", {"freeformTags": "not-an-object"}
    )
    assert refused.status_code == 400
    assert "freeformTags must be an object" in refused.text


async def test_a_key_with_no_name_prefix_sees_no_queue(api: Api, oracle_app: FastAPI) -> None:
    await make(api, "visible-to-the-owner")
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=NO_PREFIX,
        cloud="oracle",
        public_key=public,
        queue_prefix=None,
        group_prefix=None,
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        listing = await Api(http, private, NO_PREFIX).send("GET", QUEUES)
    assert listing.status_code == 200, listing.text
    assert listing.json()["items"] == []

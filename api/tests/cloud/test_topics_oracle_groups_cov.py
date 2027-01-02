"""Oracle consumer groups: a group is read, listed and changed through its filters and tags, a key
that may not use a group's name gets not found, a message call names a group of its own queue, and
a group whose dead-letter feed is gone can still be removed."""

from fastapi import FastAPI
from sqlalchemy import select

from app.models import CloudFeed

from .test_topics_oracle_queues import CAPABLE, GROUPS, QUEUES, make
from .topics_oracle_support import Api, api, limited_api, oracle_app  # noqa: F401


async def group_of(api: Api, queue_id: str, name: str) -> str:
    made = await api.send("POST", GROUPS, {"displayName": name, "queueId": queue_id})
    assert made.status_code == 200, made.text
    group_id: str = made.json()["id"]
    return group_id


async def test_a_group_is_listed_by_name_and_by_id(api: Api) -> None:
    queue, _ = await make(api, "lists", capabilities=CAPABLE)
    group_id = await group_of(api, queue["id"], "Billing")
    await group_of(api, queue["id"], "Shipping")
    everything = await api.send("GET", GROUPS)
    assert {item["id"] for item in everything.json()["items"]} >= {group_id}
    by_name = await api.send("GET", GROUPS, query="displayName=Billing")
    assert [item["id"] for item in by_name.json()["items"]] == [group_id]
    by_id = await api.send("GET", GROUPS, query=f"id={group_id}")
    assert [item["id"] for item in by_id.json()["items"]] == [group_id]
    nothing = await api.send("GET", GROUPS, query="id=ocid1.consumergroup.oc1..no")
    assert nothing.json()["items"] == []


async def test_a_group_can_change_its_tags_and_keep_its_name_when_none_is_sent(api: Api) -> None:
    queue, _ = await make(api, "tags", capabilities=CAPABLE)
    group_id = await group_of(api, queue["id"], "Tagged")
    changed = await api.send(
        "PUT",
        f"{GROUPS}/{group_id}",
        {
            "isEnabled": False,
            "freeformTags": {"team": "billing"},
            "definedTags": {"ns": {"owner": "me"}},
        },
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["displayName"] == "Tagged"
    assert body["isEnabled"] is False
    assert body["freeformTags"] == {"team": "billing"}
    assert body["definedTags"] == {"ns": {"owner": "me"}}


async def test_a_group_whose_name_the_key_may_not_use_is_not_found(
    api: Api, limited_api: Api
) -> None:
    queue, _ = await make(api, "app-queue", capabilities=CAPABLE)
    group_id = await group_of(api, queue["id"], "Billing")
    hidden = await limited_api.send("GET", f"{GROUPS}/{group_id}")
    assert hidden.status_code == 404
    refused = await limited_api.send(
        "POST", GROUPS, {"displayName": "Billing", "queueId": queue["id"]}
    )
    assert refused.status_code == 404


async def test_a_message_call_naming_a_group_of_another_queue_is_not_found(api: Api) -> None:
    first, _ = await make(api, "first", capabilities=CAPABLE)
    second, _ = await make(api, "second", capabilities=CAPABLE)
    group_id = await group_of(api, first["id"], "Billing")
    wrong = await api.send(
        "GET", f"{QUEUES}/{second['id']}/messages", query=f"consumerGroupId={group_id}"
    )
    assert wrong.status_code == 404


async def test_a_group_is_removed_even_when_its_dead_letter_feed_is_already_gone(
    api: Api, oracle_app: FastAPI
) -> None:
    queue, _ = await make(api, "dead-gone", capabilities=CAPABLE)
    group_id = await group_of(api, queue["id"], "Orphan")
    async with oracle_app.state.sessions.begin() as session:
        group = await session.scalar(select(CloudFeed).where(CloudFeed.name == group_id))
        assert group is not None
        dead = await session.get(CloudFeed, int(group.settings["dead"]))
        assert dead is not None
        await session.delete(dead)
    removed = await api.send("DELETE", f"{GROUPS}/{group_id}")
    assert removed.status_code == 204
    assert (await api.send("GET", f"{GROUPS}/{group_id}")).status_code == 404

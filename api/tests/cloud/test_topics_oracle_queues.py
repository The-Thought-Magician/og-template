"""Oracle Queue's admin calls over the server: queues, their updates and limits, consumer groups,
purge, compartments and deletes. Signed as the official client signs them."""

from typing import Any

from .topics_oracle_support import COMPARTMENT, Api, api, limited_api, oracle_app  # noqa: F401

QUEUES = "/20210201/queues"
GROUPS = "/20210201/consumerGroups"
CAPABLE = [{"type": "CONSUMER_GROUPS"}]


async def make(api: Api, name: str = "orders", **fields: Any) -> tuple[dict[str, Any], str]:
    body = {"displayName": name, "compartmentId": COMPARTMENT, **fields}
    response = await api.send("POST", QUEUES, body)
    assert response.status_code == 200, response.text
    return response.json(), response.headers["opc-work-request-id"]


async def test_a_queue_is_made_read_and_listed(api: Api) -> None:
    queue, work = await make(api, retentionInSeconds=3600, deadLetterQueueDeliveryCount=5)
    assert queue["lifecycleState"] == "ACTIVE"
    assert queue["queueType"] == "STANDARD"
    assert queue["retentionInSeconds"] == 3600
    assert queue["deadLetterQueueDeliveryCount"] == 5
    assert queue["messagesEndpoint"].startswith("http://127.0.0.1")
    got = await api.send("GET", f"{QUEUES}/{queue['id']}")
    assert got.json()["id"] == queue["id"]
    listed = await api.send("GET", QUEUES, query=f"compartmentId={COMPARTMENT}&limit=10")
    assert [item["id"] for item in listed.json()["items"]] == [queue["id"]]
    assert work.startswith("ocid1.queueworkrequest.")


async def test_a_list_pages_with_the_next_page_header(api: Api) -> None:
    for name in ("a", "b", "c"):
        await make(api, name)
    first = await api.send("GET", QUEUES, query="limit=2")
    assert len(first.json()["items"]) == 2
    assert "opc-next-page" in first.headers
    second = await api.send("GET", QUEUES, query=f"limit=2&page={first.headers['opc-next-page']}")
    assert len(second.json()["items"]) == 1
    assert "opc-next-page" not in second.headers


async def test_a_list_filters_by_what_the_queue_has(api: Api) -> None:
    await make(api, "f1")
    by_name = await api.send("GET", QUEUES, query="displayName=f1")
    assert len(by_name.json()["items"]) == 1
    deleted = await api.send("GET", QUEUES, query="lifecycleState=DELETED")
    assert deleted.json()["items"] == []
    assert (await api.send("GET", QUEUES, query="id=ocid1.queue.oc1..no")).json()["items"] == []


async def test_a_queue_is_updated_and_what_is_fixed_is_kept(api: Api) -> None:
    queue, _ = await make(api)
    response = await api.send(
        "PUT",
        f"{QUEUES}/{queue['id']}",
        {
            "visibilityInSeconds": 60,
            "displayName": "renamed",
            "timeoutInSeconds": 10,
            "deadLetterQueueDeliveryCount": 2,
            "freeformTags": {"a": "b"},
            "definedTags": {"ns": {"k": "v"}},
        },
    )
    body = response.json()
    assert body["visibilityInSeconds"] == 60
    assert body["displayName"] == "renamed"
    assert body["timeoutInSeconds"] == 10
    assert body["freeformTags"] == {"a": "b"}
    assert body["definedTags"] == {"ns": {"k": "v"}}
    changed = await api.send("PUT", f"{QUEUES}/{queue['id']}", {"queueType": "FIFO"})
    assert changed.status_code == 400
    fifo = await api.send(
        "PUT",
        f"{QUEUES}/{queue['id']}",
        {"fifoConfig": {"isContentBasedDedupEnabled": "TRUE"}},
    )
    assert fifo.status_code == 400
    bad_range = await api.send("PUT", f"{QUEUES}/{queue['id']}", {"timeoutInSeconds": 31})
    assert bad_range.status_code == 400


async def test_a_field_this_server_does_not_build_is_refused(api: Api) -> None:
    refused: list[dict[str, Any]] = [
        {"customEncryptionKeyId": "ocid1.key.oc1..k"},
        {"channelConsumptionLimit": 0.1},
        {"capabilities": [{"type": "LARGE_MESSAGES"}]},
        {"fifoConfig": {}},
        {"queueType": "SOMETHING"},
        {"retentionInSeconds": 5},
        {"messageDeduplicationId": "x"},
    ]
    for fields in refused:
        response = await api.send(
            "POST", QUEUES, {"displayName": "x", "compartmentId": COMPARTMENT, **fields}
        )
        assert response.status_code == 400, fields


async def test_a_fifo_queue_keeps_its_config_and_has_no_groups(api: Api) -> None:
    fifo = {"isContentBasedDedupEnabled": "TRUE", "deduplicationWindowSeconds": 60}
    queue, _ = await make(api, "f", queueType="FIFO", fifoConfig=fifo)
    assert queue["fifoConfig"] == {
        "isContentBasedDedupEnabled": "TRUE",
        "deduplicationWindowSeconds": 60,
        "maxInflightPerChannel": 1,
    }
    group = await api.send("POST", GROUPS, {"displayName": "g", "queueId": queue["id"]})
    assert group.status_code == 400
    missing = await api.send(
        "POST", QUEUES, {"displayName": "f2", "compartmentId": COMPARTMENT, "queueType": "FIFO"}
    )
    assert missing.status_code == 400


async def test_a_consumer_group_is_made_read_changed_and_removed(api: Api) -> None:
    queue, _ = await make(api, capabilities=CAPABLE)
    made = await api.send(
        "POST", GROUPS, {"displayName": "Billing", "queueId": queue["id"], "isEnabled": True}
    )
    assert made.status_code == 200
    group = made.json()
    assert group["queueId"] == queue["id"]
    same_name = await api.send("POST", GROUPS, {"displayName": "billing", "queueId": queue["id"]})
    assert same_name.status_code == 409
    filtered = await api.send(
        "POST", GROUPS, {"displayName": "f", "queueId": queue["id"], "filter": "x > 1"}
    )
    assert filtered.status_code == 400
    listed = await api.send("GET", GROUPS, query=f"queueId={queue['id']}")
    assert [item["id"] for item in listed.json()["items"]] == [group["id"]]
    updated = await api.send(
        "PUT", f"{GROUPS}/{group['id']}", {"displayName": "Other", "isEnabled": False}
    )
    assert updated.json()["isEnabled"] is False
    assert updated.json()["displayName"] == "Other"
    removed = await api.send("DELETE", f"{GROUPS}/{group['id']}")
    assert removed.status_code == 204
    assert (await api.send("GET", f"{GROUPS}/{group['id']}")).status_code == 404


async def test_a_group_needs_the_capability_and_a_queue_may_hold_ten(api: Api) -> None:
    plain, _ = await make(api, "plain")
    refused = await api.send("POST", GROUPS, {"displayName": "g", "queueId": plain["id"]})
    assert refused.status_code == 400
    queue, _ = await make(api, "many", capabilities=CAPABLE)
    for number in range(10):
        made = await api.send("POST", GROUPS, {"displayName": f"g{number}", "queueId": queue["id"]})
        assert made.status_code == 200
    eleventh = await api.send("POST", GROUPS, {"displayName": "g10", "queueId": queue["id"]})
    assert eleventh.status_code == 400
    assert eleventh.json()["code"] == "LimitExceeded"


async def test_the_capability_is_kept_while_groups_exist(api: Api) -> None:
    queue, _ = await make(api, capabilities=CAPABLE)
    group = await api.send("POST", GROUPS, {"displayName": "g", "queueId": queue["id"]})
    refused = await api.send("PUT", f"{QUEUES}/{queue['id']}", {"capabilities": []})
    assert refused.status_code == 400
    await api.send("DELETE", f"{GROUPS}/{group.json()['id']}")
    removed = await api.send("PUT", f"{QUEUES}/{queue['id']}", {"capabilities": []})
    assert removed.status_code == 200
    assert removed.json()["capabilities"] == []


async def test_purge_empties_the_chosen_parts(api: Api) -> None:
    queue, _ = await make(api)
    path = f"{QUEUES}/{queue['id']}/messages"
    await api.send("POST", path, {"messages": [{"content": "a"}, {"content": "b"}]})
    stats_path = f"{QUEUES}/{queue['id']}/stats"
    purge = f"{QUEUES}/{queue['id']}/actions/purge"
    assert (await api.send("POST", purge, {})).status_code == 400
    assert (await api.send("POST", purge, {"purgeType": "SOME"})).status_code == 400
    bad_channels = {"purgeType": "NORMAL", "channelIds": "x"}
    assert (await api.send("POST", purge, bad_channels)).status_code == 400
    response = await api.send("POST", purge, {"purgeType": "NORMAL"})
    assert response.status_code == 204
    stats = await api.send("GET", stats_path)
    assert stats.json()["queue"]["visibleMessages"] == 0
    both = await api.send("POST", purge, {"purgeType": "BOTH"})
    assert both.status_code == 204


async def test_a_compartment_can_be_changed_and_a_queue_is_deleted_with_its_groups(
    api: Api,
) -> None:
    queue, _ = await make(api, capabilities=CAPABLE)
    group = await api.send("POST", GROUPS, {"displayName": "g", "queueId": queue["id"]})
    moved = await api.send(
        "POST",
        f"{QUEUES}/{queue['id']}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..other"},
    )
    assert moved.status_code == 204
    got = await api.send("GET", f"{QUEUES}/{queue['id']}")
    assert got.json()["compartmentId"] == "ocid1.compartment.oc1..other"
    deleted = await api.send("DELETE", f"{QUEUES}/{queue['id']}")
    assert deleted.status_code == 204
    assert (await api.send("GET", f"{QUEUES}/{queue['id']}")).status_code == 404
    assert (await api.send("GET", f"{GROUPS}/{group.json()['id']}")).status_code == 404


async def test_a_limited_key_lists_and_changes_only_its_names(limited_api: Api) -> None:
    await limited_api.send("POST", QUEUES, {"displayName": "app-1", "compartmentId": COMPARTMENT})
    await limited_api.send("POST", QUEUES, {"displayName": "other", "compartmentId": COMPARTMENT})
    listed = await limited_api.send("GET", QUEUES)
    assert [item["displayName"] for item in listed.json()["items"]] == ["app-1"]


async def test_an_update_with_a_condition_is_refused(api: Api) -> None:
    queue, _ = await make(api)
    response = await api.send(
        "PUT",
        f"{QUEUES}/{queue['id']}",
        {"visibilityInSeconds": 5},
        headers={"if-match": "etag"},
    )
    assert response.status_code == 412

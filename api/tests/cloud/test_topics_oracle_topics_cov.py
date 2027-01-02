"""Oracle Notifications topics: a compartment must be an OCID, the list filters by name, id and
compartment, and a list that asks for a lifecycle other than ACTIVE is empty."""

from typing import Any

from .topics_oracle_support import COMPARTMENT, Api, api, limited_api, oracle_app  # noqa: F401

TOPICS = "/20181201/topics"
OTHER = "ocid1.compartment.oc1..other"


async def topic(api: Api, name: str, compartment: str = COMPARTMENT) -> dict[str, Any]:
    made = await api.send("POST", TOPICS, {"name": name, "compartmentId": compartment})
    assert made.status_code == 200, made.text
    body: dict[str, Any] = made.json()
    return body


async def test_a_topic_compartment_must_be_an_ocid(api: Api) -> None:
    refused = await api.send("POST", TOPICS, {"name": "bad", "compartmentId": "not-an-ocid"})
    assert refused.status_code == 400
    assert "compartmentId must be an OCID" in refused.text


async def test_topics_are_listed_by_name_by_id_and_by_compartment(api: Api) -> None:
    alpha = await topic(api, "alpha")
    beta = await topic(api, "beta", OTHER)
    everything = await api.send("GET", TOPICS)
    assert {item["name"] for item in everything.json()["items"]} == {"alpha", "beta"}
    by_name = await api.send("GET", TOPICS, query="name=alpha")
    assert [item["topicId"] for item in by_name.json()["items"]] == [alpha["topicId"]]
    by_id = await api.send("GET", TOPICS, query=f"id={beta['topicId']}")
    assert [item["name"] for item in by_id.json()["items"]] == ["beta"]
    by_compartment = await api.send("GET", TOPICS, query=f"compartmentId={OTHER}")
    assert [item["name"] for item in by_compartment.json()["items"]] == ["beta"]


async def test_a_topic_list_that_asks_for_another_lifecycle_is_empty(api: Api) -> None:
    await topic(api, "gamma")
    deleted = await api.send("GET", TOPICS, query="lifecycleState=DELETED")
    assert deleted.status_code == 200
    assert deleted.json()["items"] == []

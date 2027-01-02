"""Oracle work requests in a list: one is found by its id, and a list with no compartment shows
the requests of every compartment."""

from .test_topics_oracle_queues import COMPARTMENT
from .topics_oracle_support import Api, api, oracle_app  # noqa: F401

QUEUES = "/20210201/queues"
WORK = "/20210201/workRequests"


async def work_of(api: Api, name: str, compartment: str = COMPARTMENT) -> str:
    made = await api.send("POST", QUEUES, {"displayName": name, "compartmentId": compartment})
    assert made.status_code == 200, made.text
    work: str = made.headers["opc-work-request-id"]
    return work


async def test_a_list_without_a_compartment_shows_every_work_request(api: Api) -> None:
    first = await work_of(api, "w-one")
    second = await work_of(api, "w-two", "ocid1.compartment.oc1..other")
    listed = await api.send("GET", WORK)
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()["items"]} >= {first, second}


async def test_a_list_by_work_request_id_shows_only_that_request(api: Api) -> None:
    first = await work_of(api, "w-pick")
    await work_of(api, "w-other")
    listed = await api.send("GET", WORK, query=f"workRequestId={first}")
    assert [item["id"] for item in listed.json()["items"]] == [first]

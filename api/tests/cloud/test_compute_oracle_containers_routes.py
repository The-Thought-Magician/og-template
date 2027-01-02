"""Oracle's container instances over HTTP: the switches, a full life of one instance, the refusals a
client sees, the retry token, the conditional calls, and the logs. The box is a fake driver, so no
Docker runs. The fixtures sign with the official client's signature, as the other Oracle tests
do."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import oracle_containers
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.oracle_containers_common import NO_BOX, OFF, use_settings
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.containers import ContainerSettings

from .secrets_support import rsa_pair, store_key
from .test_compute_oracle_containers_units import FakeBox
from .topics_oracle_support import KEY, Api, oracle_app  # noqa: F401

CONTAINERS = "/20210415/containerInstances"
COMPARTMENT = "ocid1.compartment.oc1..comp"
BODY = {
    "compartmentId": COMPARTMENT,
    "displayName": "web",
    "shape": "CI.Standard.Local.Flex",
    "shapeConfig": {"ocpus": 1, "memoryInGBs": 1},
    "volumes": [{"name": "data", "volumeType": "EMPTYDIR", "backingStore": "EMPTYDIR"}],
    "containers": [
        {
            "imageUrl": "alpine:3.20",
            "command": ["sleep", "60"],
            "volumeMounts": [{"mountPath": "/data", "volumeName": "data"}],
        }
    ],
}


@pytest.fixture
async def containers_api(oracle_app: FastAPI) -> AsyncIterator[Api]:  # noqa: F811
    """A key that may use every name, the service on, and a fake driver with containers on."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=KEY,
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        container_prefix="",
    )
    use_settings(OracleContainersSettings(oracle_containers_enabled=True))
    use_driver(FakeBox())  # type: ignore[arg-type]
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, KEY)
    use_settings(None)
    use_driver(None)


def test_the_address_is_claimed_and_the_others_are_not() -> None:
    assert oracle_containers.matches("/20210415/containerInstances", "", {})
    assert not oracle_containers.matches("/20180608/secrets", "", {})


async def test_with_the_service_off_every_call_is_refused_with_one_sentence(
    containers_api: Api,
) -> None:
    use_settings(OracleContainersSettings(oracle_containers_enabled=False))
    reply = await containers_api.send("POST", CONTAINERS, BODY)
    assert reply.status_code == 400
    assert reply.json() == {"code": "InvalidParameter", "message": OFF}


async def test_a_create_needs_the_driver_switch_as_well(containers_api: Api) -> None:
    use_driver(FakeBox(settings=ContainerSettings(cloud_run_containers=False)))  # type: ignore[arg-type]
    reply = await containers_api.send("POST", CONTAINERS, BODY)
    assert reply.status_code == 400
    assert reply.json()["message"] == NO_BOX


async def test_one_instance_lives_through_create_stop_start_and_delete(containers_api: Api) -> None:
    made = await containers_api.send("POST", CONTAINERS, BODY)
    assert made.status_code == 202
    instance = made.json()
    assert instance["lifecycleState"] == "ACTIVE"
    work = made.headers["opc-work-request-id"]
    done = await containers_api.send("GET", f"/20210415/workRequests/{work}")
    assert done.json()["status"] == "SUCCEEDED"
    path = f"{CONTAINERS}/{instance['id']}"
    assert (await containers_api.send("POST", f"{path}/actions/stop")).status_code == 202
    assert (await containers_api.send("GET", path)).json()["lifecycleState"] == "INACTIVE"
    assert (await containers_api.send("POST", f"{path}/actions/start")).status_code == 202
    assert (await containers_api.send("GET", path)).json()["lifecycleState"] == "ACTIVE"
    assert (await containers_api.send("DELETE", path)).status_code == 202
    assert (await containers_api.send("GET", path)).json()["lifecycleState"] == "DELETED"


async def test_a_refused_spec_is_a_400_and_leaves_no_row(containers_api: Api) -> None:
    refused = await containers_api.send(
        "POST", CONTAINERS, {**BODY, "vnics": [{"subnetId": "ocid1.subnet.oc1..s"}]}
    )
    assert refused.status_code == 400
    assert "Virtual network cards" in refused.json()["message"]
    listed = await containers_api.send("GET", CONTAINERS, query=f"compartmentId={COMPARTMENT}")
    assert listed.json() == {"items": []}


async def test_a_list_needs_the_compartment_and_sorting_is_refused(containers_api: Api) -> None:
    assert (await containers_api.send("GET", CONTAINERS)).status_code == 400
    sorted_ = await containers_api.send(
        "GET", CONTAINERS, query=f"compartmentId={COMPARTMENT}&sortBy=TIMECREATED"
    )
    assert sorted_.status_code == 400


async def test_a_retry_token_replays_the_create_and_makes_one_instance(containers_api: Api) -> None:
    headers = {"opc-retry-token": "token-1"}
    first = await containers_api.send("POST", CONTAINERS, BODY, headers=headers)
    second = await containers_api.send("POST", CONTAINERS, BODY, headers=headers)
    assert first.json()["id"] == second.json()["id"]
    assert first.headers["opc-work-request-id"] == second.headers["opc-work-request-id"]
    listed = await containers_api.send("GET", CONTAINERS, query=f"compartmentId={COMPARTMENT}")
    assert len(listed.json()["items"]) == 1


async def test_a_conditional_call_is_refused_not_ignored(containers_api: Api) -> None:
    made = await containers_api.send("POST", CONTAINERS, BODY)
    path = f"{CONTAINERS}/{made.json()['id']}"
    reply = await containers_api.send("DELETE", path, headers={"if-match": "etag"})
    assert reply.status_code == 412


async def test_the_logs_of_the_box_come_back_as_text(containers_api: Api) -> None:
    made = await containers_api.send("POST", CONTAINERS, BODY)
    container = made.json()["containers"][0]["containerId"]
    reply = await containers_api.send(
        "POST", f"/20210415/containers/{container}/actions/retrieveLogs"
    )
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/plain")
    assert "last 1000" in reply.text


async def test_an_unknown_path_and_a_wrong_method_are_answered(containers_api: Api) -> None:
    assert (await containers_api.send("GET", "/20210415/nothing")).status_code == 404
    assert (await containers_api.send("PATCH", CONTAINERS)).status_code == 405

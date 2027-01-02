"""OCI Compute instances over the server: a launch, the reads, the changes, the power actions and
the terminate, with a fake driver that can fail on one operation. The fixtures sign with the
official client's signature, as the other Oracle tests do."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import oracle_vms_calls as calls
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.settings_oracle_vms import OracleVmsSettings
from app.cloud.compute.tables_oracle_vms import CloudOciInstance
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSettings, ContainerSpec
from app.cloud.containers.driver import NOT_FOUND, Started

from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import KEY, Api, oracle_app  # noqa: F401

COMPARTMENT = "ocid1.compartment.oc1..c"
IMAGE = "ocid1.image.oc1..abc"
IMAGES = json.dumps({IMAGE: "local/img:1"})
INSTANCES = "/20160918/instances"


class VmBox:
    """A driver that keeps its boxes in a dict. `fail` names one operation that raises."""

    def __init__(self) -> None:
        self.settings = ContainerSettings(cloud_run_containers=True)
        self.running: dict[str, bool] = {}
        self.fail: str | None = None
        self.stops: list[int] = []

    def _check(self, op: str, ref: str | None = None) -> None:
        if self.fail == op:
            raise ContainerError("The box failed.")
        if ref is not None and ref not in self.running:
            raise ContainerError(NOT_FOUND)

    async def run(self, spec: ContainerSpec) -> Started:
        self._check("run")
        # The driver names the box with this server's prefix, and every later call uses that name.
        full = self.settings.container_name_prefix + spec.name
        self.running[full] = True
        return Started(id=f"docker-{full}", name=full, network="net", ports={})

    async def start(self, ref: str) -> None:
        self._check("start", ref)
        self.running[ref] = True

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self._check("stop", ref)
        self.stops.append(grace_s)
        self.running[ref] = False

    async def remove(self, ref: str) -> None:
        self._check("remove", ref)
        del self.running[ref]

    async def inspect(self, ref: str) -> dict[str, Any]:
        self._check("inspect", ref)
        return {"running": self.running[ref]}


@dataclass
class Vms:
    api: Api
    box: VmBox
    app: FastAPI


def launch_body(name: str = "vm-1", **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "compartmentId": COMPARTMENT,
        "displayName": name,
        "shape": "VM.Standard.E4.Flex",
        "shapeConfig": {"ocpus": 1, "memoryInGBs": 2},
        "imageId": IMAGE,
        "createVnicDetails": {"subnetId": "ocid1.subnet.oc1..s"},
    }
    return base | changes


@pytest.fixture
async def vms(oracle_app: FastAPI) -> AsyncIterator[Vms]:  # noqa: F811
    private, public = rsa_pair()
    await store_key(oracle_app, id=KEY, cloud="oracle", public_key=public, vm_prefix="vm-")
    box = VmBox()
    use_driver(cast(ContainerDriver, box))
    calls.use_settings(
        OracleVmsSettings(oracle_vms_enabled=True, oracle_vms_max=2, oracle_vms_images=IMAGES)
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Vms(Api(http, private, KEY), box, oracle_app)
    calls.use_settings(None)
    use_driver(None)


async def make(vms: Vms, name: str = "vm-1") -> dict[str, Any]:
    answer = await vms.api.send("POST", INSTANCES, launch_body(name))
    assert answer.status_code == 200, answer.text
    return answer.json()


async def act(vms: Vms, ocid: str, action: str) -> httpx.Response:
    return await vms.api.send("POST", f"{INSTANCES}/{ocid}", query=f"action={action}")


async def test_the_service_is_off_until_its_switch_is_on(vms: Vms) -> None:
    calls.use_settings(OracleVmsSettings(oracle_vms_enabled=False))
    answer = await vms.api.send("GET", INSTANCES, query=f"compartmentId={COMPARTMENT}")
    assert answer.status_code == 400
    assert "ORACLE_VMS_ENABLED" in answer.json()["message"]


async def test_a_launch_needs_the_box_switch(vms: Vms) -> None:
    vms.box.settings = ContainerSettings(cloud_run_containers=False)
    answer = await vms.api.send("POST", INSTANCES, launch_body())
    assert answer.status_code == 400
    assert "CLOUD_RUN_CONTAINERS" in answer.json()["message"]


async def test_an_instance_is_launched_read_and_listed(vms: Vms) -> None:
    made = await make(vms)
    assert (made["displayName"], made["lifecycleState"]) == ("vm-1", "RUNNING")
    assert made["sourceDetails"]["imageId"] == IMAGE
    assert made["shapeConfig"]["ocpus"] == 1
    assert made["launchMode"] == "NATIVE"
    got = await vms.api.send("GET", f"{INSTANCES}/{made['id']}")
    assert got.json()["lifecycleState"] == "RUNNING"
    listed = await vms.api.send("GET", INSTANCES, query=f"compartmentId={COMPARTMENT}")
    assert [item["id"] for item in listed.json()] == [made["id"]]
    by_name = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&displayName=vm-1"
    )
    assert len(by_name.json()) == 1
    other_name = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&displayName=vm-9"
    )
    assert other_name.json() == []
    stopped = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&lifecycleState=STOPPED"
    )
    assert stopped.json() == []


async def test_the_list_needs_a_compartment_refuses_sorting_and_repeats(vms: Vms) -> None:
    await make(vms)
    no_compartment = await vms.api.send("GET", INSTANCES)
    assert no_compartment.status_code == 400
    sorted_list = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&sortBy=TIMECREATED"
    )
    assert sorted_list.status_code == 400
    repeated = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&compartmentId=x"
    )
    assert repeated.status_code == 400


async def test_the_list_pages_by_the_next_page_header(vms: Vms) -> None:
    first = await make(vms, "vm-1")
    second = await make(vms, "vm-2")
    page_one = await vms.api.send("GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&limit=1")
    assert len(page_one.json()) == 1
    token = page_one.headers["opc-next-page"]
    page_two = await vms.api.send(
        "GET", INSTANCES, query=f"compartmentId={COMPARTMENT}&limit=1&page={token}"
    )
    seen = [page_one.json()[0]["id"], page_two.json()[0]["id"]]
    assert sorted(seen) == sorted([first["id"], second["id"]])


async def test_an_instance_is_changed_and_a_shape_or_image_change_is_refused(vms: Vms) -> None:
    made = await make(vms)
    path = f"{INSTANCES}/{made['id']}"
    changed = await vms.api.send(
        "PUT",
        path,
        {
            "displayName": "vm-2",
            "freeformTags": {"k": "v"},
            "definedTags": {"ns": {"k": "v"}},
            "metadata": {"user_data": "x"},
            "shapeConfig": {"ocpus": 1, "memoryInGBs": 2},
        },
    )
    assert changed.status_code == 200
    body = changed.json()
    assert body["displayName"] == "vm-2"
    assert body["freeformTags"] == {"k": "v"}
    assert body["definedTags"] == {"ns": {"k": "v"}}
    assert body["metadata"] == {"user_data": "x"}
    for extra in ({"imageId": IMAGE}, {"shapeConfig": {"ocpus": 2, "memoryInGBs": 2}}):
        refused = await vms.api.send("PUT", path, extra)
        assert refused.status_code == 400
    unknown = await vms.api.send("PUT", path, {"bogusField": 1})
    assert unknown.status_code == 400
    outside = await vms.api.send("PUT", path, {"displayName": "other"})
    assert outside.status_code == 404
    not_text = await vms.api.send("PUT", path, {"displayName": 5})
    assert not_text.status_code == 404
    bad_metadata = await vms.api.send("PUT", path, {"metadata": "x"})
    assert bad_metadata.status_code == 400


async def test_power_actions_follow_the_state_of_the_box(vms: Vms) -> None:
    made = await make(vms)
    ocid = made["id"]
    assert (await act(vms, ocid, "START")).status_code == 409
    stopped = await act(vms, ocid, "STOP")
    assert stopped.json()["lifecycleState"] == "STOPPED"
    assert (await act(vms, ocid, "STOP")).status_code == 409
    started = await act(vms, ocid, "START")
    assert started.json()["lifecycleState"] == "RUNNING"
    soft = await act(vms, ocid, "SOFTRESET")
    assert soft.json()["lifecycleState"] == "RUNNING"
    assert vms.box.stops[-1] == 30
    assert (await act(vms, ocid, "SOFTSTOP")).json()["lifecycleState"] == "STOPPED"
    assert vms.box.stops[-1] == 30
    assert (await act(vms, ocid, "RESET")).status_code == 409
    assert (await act(vms, ocid, "DIAGNOSTICREBOOT")).status_code == 400
    assert (await act(vms, ocid, "NOPE")).status_code == 400
    no_action = await vms.api.send("POST", f"{INSTANCES}/{ocid}")
    assert no_action.status_code == 400


async def test_a_start_makes_the_box_again_when_the_driver_has_none(vms: Vms) -> None:
    made = await make(vms)
    await act(vms, made["id"], "STOP")
    vms.box.running.clear()
    again = await act(vms, made["id"], "START")
    assert again.status_code == 200
    assert again.json()["lifecycleState"] == "RUNNING"
    assert len(vms.box.running) == 1


async def test_the_stored_state_is_shown_while_the_box_switch_is_off(vms: Vms) -> None:
    made = await make(vms)
    vms.box.settings = ContainerSettings(cloud_run_containers=False)
    got = await vms.api.send("GET", f"{INSTANCES}/{made['id']}")
    assert got.json()["lifecycleState"] == "RUNNING"


@pytest.mark.parametrize("failing", ["stop", "start", "inspect"])
async def test_a_driver_failure_on_an_action_is_a_conflict(vms: Vms, failing: str) -> None:
    made = await make(vms)
    await act(vms, made["id"], "STOP")
    if failing == "start":
        vms.box.fail = "start"
        answer = await act(vms, made["id"], "START")
    elif failing == "stop":
        await act(vms, made["id"], "START")
        vms.box.fail = "stop"
        answer = await act(vms, made["id"], "STOP")
    else:
        vms.box.fail = "inspect"
        answer = await vms.api.send("GET", f"{INSTANCES}/{made['id']}")
    assert answer.status_code == 409
    assert answer.json()["message"] == "The box failed."


async def test_terminate_removes_the_box_and_a_second_terminate_is_a_conflict(vms: Vms) -> None:
    made = await make(vms)
    path = f"{INSTANCES}/{made['id']}"
    assert (await vms.api.send("DELETE", path)).status_code == 204
    assert vms.box.running == {}
    got = await vms.api.send("GET", path)
    assert got.json()["lifecycleState"] == "TERMINATED"
    assert (await vms.api.send("DELETE", path)).status_code == 409
    assert (await act(vms, made["id"], "START")).status_code == 409


async def test_a_terminate_that_the_box_refuses_keeps_the_instance(vms: Vms) -> None:
    made = await make(vms)
    vms.box.fail = "remove"
    answer = await vms.api.send("DELETE", f"{INSTANCES}/{made['id']}")
    assert answer.status_code == 409
    vms.box.fail = None
    got = await vms.api.send("GET", f"{INSTANCES}/{made['id']}")
    assert got.json()["lifecycleState"] == "RUNNING"


async def test_a_launch_is_refused_at_the_limit_or_by_a_rule_and_leaves_no_row(vms: Vms) -> None:
    await make(vms, "vm-1")
    await make(vms, "vm-2")
    full = await vms.api.send("POST", INSTANCES, launch_body("vm-3"))
    assert full.status_code == 400
    assert "2 instances" in full.json()["message"]
    vms.box.settings = ContainerSettings(cloud_run_containers=True)
    calls.use_settings(
        OracleVmsSettings(oracle_vms_enabled=True, oracle_vms_max=5, oracle_vms_images=IMAGES)
    )
    big = await vms.api.send(
        "POST", INSTANCES, launch_body("vm-4", shapeConfig={"ocpus": 1, "memoryInGBs": 4})
    )
    assert big.status_code == 400
    wrong_shape = await vms.api.send("POST", INSTANCES, launch_body("vm-5", shape="VM.Standard2.1"))
    assert wrong_shape.status_code == 400
    outside = await vms.api.send("POST", INSTANCES, launch_body("other"))
    assert outside.status_code == 404
    not_json_object = await vms.api.send("POST", INSTANCES, [])
    assert not_json_object.status_code == 400
    vms.box.fail = "run"
    broken = await vms.api.send("POST", INSTANCES, launch_body("vm-6"))
    assert broken.status_code == 409
    vms.box.fail = None
    listed = await vms.api.send("GET", INSTANCES, query=f"compartmentId={COMPARTMENT}")
    assert len(listed.json()) == 2


async def test_an_instance_of_another_scope_or_prefix_is_not_found(vms: Vms) -> None:
    made = await make(vms)
    async with vms.app.state.sessions.begin() as session:
        row = await session.get(CloudOciInstance, made["id"])
        assert row is not None
        row.display_name = "other"
    assert (await vms.api.send("GET", f"{INSTANCES}/{made['id']}")).status_code == 404
    async with vms.app.state.sessions.begin() as session:
        row = await session.get(CloudOciInstance, made["id"])
        assert row is not None
        row.display_name = "vm-1"
        row.scope = "another-scope"
    assert (await vms.api.send("GET", f"{INSTANCES}/{made['id']}")).status_code == 404


async def test_the_shapes_are_listed_in_pages(vms: Vms) -> None:
    shapes = await vms.api.send("GET", "/20160918/shapes")
    names = [item["shape"] for item in shapes.json()]
    assert "VM.Standard.E4.Flex" in names
    assert names == sorted(names)
    one = await vms.api.send("GET", "/20160918/shapes", query="limit=1")
    assert len(one.json()) == 1
    assert "opc-next-page" in one.headers


async def test_paths_that_name_nothing_or_take_another_method_are_answered(vms: Vms) -> None:
    made = await make(vms)
    assert (await vms.api.send("GET", f"{INSTANCES}/{made['id']}/extra")).status_code == 404
    assert (await vms.api.send("PATCH", INSTANCES)).status_code == 405
    later = await vms.api.send("GET", "/20160918/vnicAttachments")
    assert later.status_code == 400
    assert "VNIC attachments" in later.json()["message"]


async def test_a_change_without_metadata_keeps_the_old_metadata(vms: Vms) -> None:
    made = await make(vms)
    await vms.api.send("PUT", f"{INSTANCES}/{made['id']}", {"metadata": {"a": "1"}})
    renamed = await vms.api.send("PUT", f"{INSTANCES}/{made['id']}", {"displayName": "vm-3"})
    assert renamed.status_code == 200
    assert (renamed.json()["displayName"], renamed.json()["metadata"]) == ("vm-3", {"a": "1"})


async def test_a_terminate_after_the_box_is_gone_still_ends_the_instance(vms: Vms) -> None:
    made = await make(vms)
    vms.box.running.clear()
    answer = await vms.api.send("DELETE", f"{INSTANCES}/{made['id']}")
    assert answer.status_code == 204


async def test_a_terminate_of_an_instance_with_no_box_name_makes_no_box_call(vms: Vms) -> None:
    made = await make(vms)
    async with vms.app.state.sessions.begin() as session:
        row = await session.get(CloudOciInstance, made["id"])
        assert row is not None
        row.driver_name = None
    answer = await vms.api.send("DELETE", f"{INSTANCES}/{made['id']}")
    assert answer.status_code == 204
    assert vms.box.running != {}

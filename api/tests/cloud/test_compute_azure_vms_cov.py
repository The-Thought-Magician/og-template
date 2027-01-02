"""Virtual machines through the Azure door: the reads (one, a group's list, a location's list, the
instance view), the changes (tags, a size that cannot change, a missing machine) and the power calls
(start, power off, deallocate, restart).

The driver is the fake box from the disks tests. Each power state is read back from the box, so a
call that does not reach the box fails its test.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_containers_route as route
from app.cloud.compute import azure_containers_run as run
from app.config import Settings
from tests.cloud.test_compute_azure_vms_disks import (
    API,
    BASE,
    FakeBox,
    body,
    send,
    vm_box,
)

SUB_PATH = BASE.rsplit("/resourceGroups/", 1)[0]
LOCATIONS = f"{SUB_PATH}/providers/Microsoft.Compute/locations/westeurope/virtualMachines"
EXPAND = "&$expand=instanceView"


async def expanded(
    cloud: FastAPI, settings: Settings, path: str, extra: str = EXPAND
) -> tuple[int, Any]:
    """A read of one path, with the query's extra part (the instance view, by default)."""
    request = Request(
        method="GET",
        raw_path=path,
        query=f"api-version={API}{extra}",
        headers={},
        body=b"",
        request_id="req-1",
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        response = await route.answer(call)
    return response.status_code, json.loads(bytes(response.body))


def ref_of(name: str) -> str:
    return run.driver_name(name)


async def test_a_read_with_the_instance_view_shows_the_power_state(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    _, payload = await expanded(cloud, cloud_settings, f"{BASE}/web-1")
    statuses = payload["properties"]["instanceView"]["statuses"]
    assert payload["properties"]["instanceView"]["computerName"] == "web-1"
    assert {
        "code": "PowerState/running",
        "level": "Info",
        "displayStatus": "VM running",
    } in statuses


async def test_the_group_list_shows_each_machine_of_the_group(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-2", body([]))
    status, payload = await expanded(cloud, cloud_settings, BASE)
    assert status == 200
    assert sorted(item["name"] for item in payload["value"]) == ["web-1", "web-2"]
    assert all("instanceView" in item["properties"] for item in payload["value"])


async def test_the_location_list_shows_only_the_machines_in_that_location(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    elsewhere = body([])
    elsewhere["location"] = "northeurope"
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-2", elsewhere)
    status, payload = await expanded(cloud, cloud_settings, LOCATIONS, extra="")
    assert status == 200
    assert [item["name"] for item in payload["value"]] == ["web-1"]


async def test_a_machine_that_is_not_there_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await expanded(cloud, cloud_settings, f"{BASE}/web-9", extra="")
    assert refused.value.code == "ResourceNotFound"


async def test_the_instance_view_action_lists_the_statuses(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    status, payload = await send(
        cloud, cloud_settings, "GET", f"{BASE}/web-1", action="/instanceView"
    )
    assert status == 200
    assert payload["computerName"] == "web-1"
    assert payload["statuses"][1]["code"] == "PowerState/running"


async def test_a_patch_changes_only_the_tags(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    status, payload = await send(
        cloud, cloud_settings, "PATCH", f"{BASE}/web-1", {"tags": {"team": "ops"}}
    )
    assert status == 200
    assert payload["tags"] == {"team": "ops"}


async def test_a_patch_with_a_field_other_than_tags_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PATCH", f"{BASE}/web-1", {"location": "westeurope"})
    assert refused.value.code == "InvalidRequestContent"
    assert "is not built on this machine" in refused.value.message


async def test_a_machine_cannot_change_its_size_in_place(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    bigger = body([])
    bigger["properties"]["hardwareProfile"] = {"vmSize": "Standard_B2s"}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", bigger)
    assert refused.value.code == "OperationNotAllowed"
    assert "Changing the size of a machine" in refused.value.message


async def test_a_power_off_stops_the_box_and_a_start_runs_it_again(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    assert vm_box.boxes[ref_of("web-1")] is True
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1", action="/powerOff")
    assert vm_box.boxes[ref_of("web-1")] is False
    _, payload = await expanded(cloud, cloud_settings, f"{BASE}/web-1")
    assert payload["properties"]["instanceView"]["statuses"][1]["code"] == "PowerState/stopped"
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1", action="/start")
    assert vm_box.boxes[ref_of("web-1")] is True


async def test_a_deallocated_machine_shows_as_deallocated(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1", action="/deallocate")
    assert vm_box.boxes[ref_of("web-1")] is False
    _, payload = await expanded(cloud, cloud_settings, f"{BASE}/web-1")
    assert payload["properties"]["instanceView"]["statuses"][1]["code"] == "PowerState/deallocated"


async def test_a_restart_removes_the_box_and_runs_it_again(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1", action="/restart")
    assert vm_box.removed == [ref_of("web-1")]
    assert len(vm_box.specs) == 2
    assert vm_box.boxes[ref_of("web-1")] is True


async def test_a_deleted_machine_is_not_found_after_its_delete(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    with pytest.raises(Refused) as refused:
        await expanded(cloud, cloud_settings, f"{BASE}/web-1", extra="")
    assert refused.value.code == "ResourceNotFound"


async def test_the_size_list_shows_the_sizes_this_machine_builds(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    status, payload = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1", action="/vmSizes")
    assert status == 200
    names = [item["name"] for item in payload["value"]]
    assert "Standard_B1s" in names


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["vm_box"]

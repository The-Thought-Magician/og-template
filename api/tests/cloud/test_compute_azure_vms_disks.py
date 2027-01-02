"""Virtual machines with empty data disks, through `azure_containers_route.answer` with the database
and a fake driver.

The driver is a dict of boxes and volumes. Each refusal of a data disk, and each refused suspend or
resume, is one test.
Only the Azure sign-in and the container driver are stubbed.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_containers_route as route
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute import azure_vms as vms
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSettings
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND
from app.config import Settings

SUB = "0f6c1b2a-3d4e-4f50-8a6b-7c8d9e0f1a2b"
API = route.API_VERSIONS["Microsoft.Compute"]
BASE = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines"
IMAGES = '{"Canonical/0001/22_04": "local/ubuntu:22.04"}'


@dataclass
class FakeBox:
    """A driver that keeps boxes and volumes in dicts. Each volume has its size in MB."""

    settings: ContainerSettings = field(
        default_factory=lambda: ContainerSettings(
            cloud_run_containers=True,
            container_max_memory_mb=16384,
            container_total_memory_mb=65536,
            container_max_cpus=8,
            container_total_cpus=32,
            container_max_pids=512,
            container_max_disk_mb=10240,
            container_total_disk_mb=200000,
        )
    )
    boxes: dict[str, bool] = field(default_factory=dict)
    volumes: dict[str, int] = field(default_factory=dict)
    specs: list[Any] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    removed_volumes: list[str] = field(default_factory=list)

    async def run(self, spec: Any) -> None:
        self.specs.append(spec)
        # The real driver adds its name prefix, so a lookup by the driver's name finds the box.
        self.boxes[self.settings.container_name_prefix + spec.name] = True

    async def start(self, ref: str) -> None:
        self.boxes[ref] = True

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.boxes[ref] = False

    async def remove(self, ref: str) -> None:
        self.removed.append(ref)
        self.boxes.pop(ref, None)

    async def inspect(self, ref: str) -> dict[str, bool]:
        if ref not in self.boxes:
            raise ContainerError(NOT_FOUND)
        return {"running": self.boxes[ref]}

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.volumes[name] = size_mb

    async def volume_remove(self, name: str) -> None:
        if name not in self.volumes:
            raise ContainerError(NO_VOLUME)
        del self.volumes[name]
        self.removed_volumes.append(name)


@pytest.fixture
def vm_box(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBox]:
    fake = FakeBox()
    settings = AzureContainersSettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        cloud_azure_vms=True,
        cloud_azure_vms_images=IMAGES,
    )
    run.use_driver(cast(ContainerDriver, fake))
    monkeypatch.setattr(route, "azure_containers_settings", lambda: settings)
    monkeypatch.setattr(vms, "azure_containers_settings", lambda: settings)

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", vm_prefix="web")

    monkeypatch.setattr(route, "arm_caller", caller)
    yield fake
    run.use_driver(None)


def disk(lun: int = 0, size: int = 2, **extra: Any) -> dict[str, Any]:
    return {"lun": lun, "createOption": "Empty", "diskSizeGB": size, **extra}


def body(disks: list[dict[str, Any]] | None = None, **props: Any) -> dict[str, Any]:
    storage: dict[str, Any] = {
        "imageReference": {"publisher": "Canonical", "offer": "0001", "sku": "22_04"},
        "osDisk": {"createOption": "FromImage"},
    }
    if disks is not None:
        storage["dataDisks"] = disks
    return {
        "location": "westeurope",
        "properties": {
            "hardwareProfile": {"vmSize": "Standard_B1s"},
            "storageProfile": storage,
            **props,
        },
    }


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    action: str = "",
) -> tuple[int, Any]:
    """One call through the route's door, in one transaction. A refusal is raised as `Refused`."""
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method,
        raw_path=path + action,
        query=f"api-version={API}",
        headers={},
        body=raw,
        request_id="req-1",
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        response = await route.answer(call)
    return response.status_code, json.loads(bytes(response.body)) if response.body else None


async def test_data_disks_become_volumes_mounted_by_lun(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    status, _ = await send(
        cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2), disk(1, 1)])
    )
    assert status == 201
    assert vm_box.volumes == {"web-1-lun0": 2048, "web-1-lun1": 1024}
    assert vm_box.specs[-1].mounts == {
        "web-1-lun0": "/datadisks/lun0",
        "web-1-lun1": "/datadisks/lun1",
    }


async def test_a_get_shows_the_data_disks_as_they_were_sent(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2)]))
    _, payload = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1")
    assert payload is not None
    assert payload["properties"]["storageProfile"]["dataDisks"] == [disk(0, 2)]


async def test_a_replace_removes_only_the_volume_of_a_dropped_disk(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2), disk(1, 1)]))
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2)]))
    assert vm_box.removed_volumes == ["web-1-lun1"]
    assert vm_box.volumes == {"web-1-lun0": 2048}


async def test_a_delete_removes_every_volume_of_the_machine(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2), disk(1, 1)]))
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert vm_box.volumes == {}
    assert sorted(vm_box.removed_volumes) == ["web-1-lun0", "web-1-lun1"]


async def test_a_machine_without_data_disks_has_no_volume(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    assert vm_box.volumes == {}
    assert vm_box.specs[-1].mounts == {}


async def test_more_than_four_data_disks_are_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    disks = [disk(lun, 1) for lun in range(5)]
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body(disks))
    assert refused.value.code == "InvalidRequestContent"
    assert not vm_box.volumes


@pytest.mark.parametrize("createOption", ["Attach", "FromImage", "Copy"])
async def test_data_disks_that_are_not_empty_are_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox, createOption: str
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PUT",
            f"{BASE}/web-1",
            body([disk(0, 2, createOption=createOption)]),
        )
    assert refused.value.code == "InvalidRequestContent"
    assert not vm_box.volumes


async def test_a_repeated_lun_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(3, 1), disk(3, 2)]))
    assert refused.value.code == "InvalidRequestContent"


@pytest.mark.parametrize("lun", [-1, 64, "1", True])
async def test_a_lun_out_of_range_or_not_a_number_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox, lun: Any
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(lun, 1)]))
    assert refused.value.code == "InvalidRequestContent"


async def test_a_data_disk_without_a_size_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PUT",
            f"{BASE}/web-1",
            body([{"lun": 0, "createOption": "Empty"}]),
        )
    assert refused.value.code == "InvalidRequestContent"


@pytest.mark.parametrize("size", [0, 1025, "2"])
async def test_a_data_disk_size_out_of_range_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox, size: Any
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, size)]))
    assert refused.value.code == "InvalidRequestContent"


async def test_a_data_disk_with_a_field_not_built_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2, caching="ReadOnly")])
        )
    assert refused.value.code == "InvalidRequestContent"


async def test_a_name_too_long_for_its_volumes_is_refused(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-{'a' * 31}", body([disk(0, 2)]))
    assert refused.value.code == "InvalidRequestContent"
    assert not vm_box.volumes


async def test_hibernation_is_refused_with_the_cloud_code(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PUT",
            f"{BASE}/web-1",
            body(additionalCapabilities={"hibernationEnabled": True}),
        )
    assert refused.value.code == "InvalidRequestContent"
    assert not vm_box.specs


@pytest.mark.parametrize("action", ["suspend", "resume"])
async def test_suspend_and_resume_are_refused_with_the_cloud_code(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox, action: str
) -> None:
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([disk(0, 2)]))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/", action=action)
    assert refused.value.code == "NotSupported"
    assert refused.value.status == 400
    assert vm_box.volumes == {"web-1-lun0": 2048}

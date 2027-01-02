"""Compute Engine instances with extra disks, through `google_vms.answer` with the database and a
fake box.

Each extra disk is a driver volume named after the box. Every refusal of an extra disk, and each
refused suspend,
resume and attach call, is one test. Only the Google sign-in and the container driver are stubbed.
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
from app.cloud.compute import google_vms, google_vms_calls
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.settings_google_vms import GoogleVmsSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSettings
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND
from app.config import Settings

IMAGES = '{"debian-12": "local/debian:12"}'
ZONE = "us-central1-a"
BASE = f"/compute/v1/projects/proj-one/zones/{ZONE}/instances"


@dataclass
class FakeBox:
    """A driver that keeps boxes and volumes in dicts. Each volume has its size in MB."""

    settings: ContainerSettings = field(
        default_factory=lambda: ContainerSettings(
            cloud_run_containers=True,
            container_max_memory_mb=16384,
            container_total_memory_mb=65536,
        )
    )
    boxes: dict[str, bool] = field(default_factory=dict)
    volumes: dict[str, int] = field(default_factory=dict)
    specs: list[Any] = field(default_factory=list)
    removed_volumes: list[str] = field(default_factory=list)

    async def run(self, spec: Any) -> None:
        self.specs.append(spec)
        self.boxes[spec.name] = True

    async def start(self, ref: str) -> None:
        self.boxes[ref] = True

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.boxes[ref] = False

    async def remove(self, ref: str) -> None:
        self.boxes.pop(ref, None)

    async def inspect(self, ref: str) -> dict[str, bool]:
        if ref not in self.boxes:
            raise ContainerError(NOT_FOUND)
        return {"running": self.boxes[ref]}

    async def logs(self, ref: str, tail: int) -> str:
        return ""

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.volumes[name] = size_mb

    async def volume_remove(self, name: str) -> None:
        if name not in self.volumes:
            raise ContainerError(NO_VOLUME)
        del self.volumes[name]
        self.removed_volumes.append(name)


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBox]:
    fake = FakeBox()
    use_driver(cast(ContainerDriver, fake))
    google_vms_calls.use_settings(
        GoogleVmsSettings(google_vms_enabled=True, google_vms_images=IMAGES, google_vms_zones=ZONE)
    )

    async def caller(call: Call, service: str) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", vm_prefix="web")

    monkeypatch.setattr(google_vms.auth, "google_caller", caller)
    yield fake
    use_driver(None)
    google_vms_calls.use_settings(None)


def boot() -> dict[str, Any]:
    return {
        "boot": True,
        "initializeParams": {
            "sourceImage": "projects/debian-cloud/global/images/family/debian-12",
            "diskSizeGb": 1,
        },
    }


def extra(size: int = 1, **changes: Any) -> dict[str, Any]:
    """An extra disk as Google takes it: a new empty disk, sized in GB."""
    disk: dict[str, Any] = {
        "boot": False,
        "autoDelete": True,
        "initializeParams": {"diskSizeGb": size},
    }
    disk.update(changes)
    return disk


def body(disks: list[dict[str, Any]] | None = None, name: str = "web-1") -> dict[str, Any]:
    return {
        "name": name,
        "machineType": f"zones/{ZONE}/machineTypes/e2-small",
        "disks": [boot(), *(disks or [])],
    }


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    """One call through the module's door, in one transaction. A refusal is raised as `Refused`."""
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method, raw_path=path, query="", headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        response = await google_vms.answer(call)
    return json.loads(bytes(response.body)) if response.body else None


async def test_extra_disks_become_volumes_of_the_box_in_the_order_sent(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(2), extra(1)]))
    short = box.specs[-1].name
    assert box.volumes == {f"{short}-d1": 2048, f"{short}-d2": 1024}
    assert box.specs[-1].mounts == {f"{short}-d1": "/mnt/disks/d1", f"{short}-d2": "/mnt/disks/d2"}


async def test_the_instance_lists_its_extra_disks(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(2)]))
    payload = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1")
    disks = payload["disks"]
    assert [disk["boot"] for disk in disks] == [True, False]
    assert disks[1]["deviceName"] == "web-1-d1"
    assert disks[1]["diskSizeGb"] == "2"


async def test_a_delete_removes_the_volumes_of_the_extra_disks(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(2), extra(1)]))
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert box.volumes == {}
    assert len(box.removed_volumes) == 2


async def test_a_machine_without_extra_disks_makes_no_volume(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    assert box.volumes == {}
    assert box.specs[-1].mounts == {}


async def test_more_than_four_extra_disks_are_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([extra() for _ in range(5)]))
    assert refused.value.status == 400
    assert not box.volumes


async def test_an_extra_disk_marked_as_boot_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([extra(boot=True)]))
    assert refused.value.status == 400
    assert not box.specs


async def test_an_extra_disk_with_an_image_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    disk = extra(
        initializeParams={
            "sourceImage": "projects/debian-cloud/global/images/family/debian-12",
            "diskSizeGb": 1,
        }
    )
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([disk]))
    assert refused.value.status == 400


async def test_an_extra_disk_that_is_kept_after_delete_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([extra(autoDelete=False)]))
    assert refused.value.status == 400
    assert not box.specs


async def test_an_extra_disk_that_attaches_an_existing_disk_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    disk = extra(source="projects/proj-one/zones/us-central1-a/disks/old")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([disk]))
    assert refused.value.status == 400


async def test_an_extra_disk_with_a_disk_type_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    disk = extra(initializeParams={"diskSizeGb": 1, "diskType": "pd-ssd"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([disk]))
    assert refused.value.status == 400


@pytest.mark.parametrize("size", [None, 0, 1025, "abc", "1.5", True])
async def test_an_extra_disk_size_out_of_range_or_missing_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox, size: Any
) -> None:
    disk = {"boot": False, "initializeParams": {"diskSizeGb": size}}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body([disk]))
    assert refused.value.status == 400
    assert not box.volumes


@pytest.mark.parametrize("size", ["2", 2])
async def test_an_extra_disk_size_is_read_whether_google_sends_a_string_or_a_number(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox, size: Any
) -> None:
    """Google's JSON sends a 64-bit size as a string, such as "2"; the official client does so."""
    await send(cloud, cloud_settings, "POST", BASE, body([extra(size)]))
    assert list(box.volumes.values()) == [2048]


async def test_suspend_is_refused_with_the_cloud_code(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(1)]))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/suspend")
    assert refused.value.status == 501
    assert refused.value.code == "UNIMPLEMENTED"


async def test_resume_is_refused_with_the_cloud_code(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(1)]))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/resume")
    assert refused.value.status == 501
    assert refused.value.code == "UNIMPLEMENTED"


@pytest.mark.parametrize("action", ["attachDisk", "detachDisk"])
async def test_attach_and_detach_of_a_disk_are_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox, action: str
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body([extra(1)]))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/{action}", {})
    assert refused.value.status == 501
    assert refused.value.code == "UNIMPLEMENTED"

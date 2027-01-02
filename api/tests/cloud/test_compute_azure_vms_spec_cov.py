"""The body of a virtual machine, as Azure sends it: each field that must be of one shape, each
field this machine does not build, and the image map from the settings.

Each case sends one bad body through the door with the fake box, and checks the refusal's code and
its sentence.
"""

from collections.abc import Callable
from typing import Any, cast

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import azure_containers_route as route
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute import azure_vms as vms
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from app.cloud.containers import ContainerDriver, ContainerSettings
from app.config import Settings
from tests.cloud.test_compute_azure_vms_disks import BASE, FakeBox, body, send, vm_box

Mutate = Callable[[dict[str, Any]], None]


def _props(body_: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = body_["properties"]
    return props


def _storage(body_: dict[str, Any]) -> dict[str, Any]:
    storage: dict[str, Any] = _props(body_)["storageProfile"]
    return storage


def _set(key: str, value: Any) -> Mutate:
    def change(body_: dict[str, Any]) -> None:
        body_[key] = value

    return change


def _prop(key: str, value: Any) -> Mutate:
    def change(body_: dict[str, Any]) -> None:
        _props(body_)[key] = value

    return change


def _storage_key(key: str, value: Any) -> Mutate:
    def change(body_: dict[str, Any]) -> None:
        _storage(body_)[key] = value

    return change


def _os_disk(**fields: Any) -> Mutate:
    def change(body_: dict[str, Any]) -> None:
        _storage(body_)["osDisk"] = {"createOption": "FromImage", **fields}

    return change


def _profile(key: str, value: Any) -> Mutate:
    def change(body_: dict[str, Any]) -> None:
        _props(body_)[key] = value

    return change


CASES: list[tuple[str, Mutate, str]] = [
    ("zones", _set("zones", ["1"]), 'has "zones", which is not built'),
    ("plan", _set("plan", {"name": "x"}), 'has "plan", which is not built'),
    ("properties-not-object", _set("properties", "x"), "needs a properties object"),
    ("unknown-property", _prop("bogus", 1), "which is not built on this machine"),
    ("spot-priority", _prop("priority", "Spot"), "Only Regular priority is built"),
    ("hardware-not-object", _prop("hardwareProfile", "x"), "hardware profile with a vmSize"),
    (
        "hardware-extra-key",
        _prop("hardwareProfile", {"vmSize": "Standard_B1s", "x": 1}),
        "which is not built on this machine",
    ),
    ("storage-not-object", _prop("storageProfile", "x"), "storage profile with an image"),
    (
        "image-reference-not-object",
        _prop("storageProfile", {"imageReference": "x", "osDisk": {"createOption": "FromImage"}}),
        "publisher, an offer and a sku",
    ),
    ("os-disk-missing", _storage_key("osDisk", None), "OS disk is needed"),
    ("os-disk-attach", _os_disk(createOption="Attach"), "Only createOption FromImage"),
    ("os-disk-windows", _os_disk(osType="Windows"), "Only Linux machines"),
    ("os-disk-size-zero", _os_disk(diskSizeGB=0), "The disk size in GB"),
    ("data-disk-not-object", _storage_key("dataDisks", [5]), "A data disk is an object."),
    (
        "data-disk-name-not-text",
        _storage_key(
            "dataDisks", [{"lun": 0, "createOption": "Empty", "diskSizeGB": 1, "name": 5}]
        ),
        "data disk name must be text",
    ),
    ("os-profile-not-object", _profile("osProfile", "x"), "The OS profile is an object."),
    (
        "computer-name-not-text",
        _profile("osProfile", {"computerName": 5}),
        "The computer name must be text",
    ),
    (
        "admin-name-not-text",
        _profile("osProfile", {"adminUsername": 5}),
        "The admin user name must be text",
    ),
    ("network-profile-not-object", _profile("networkProfile", "x"), "network profile is an object"),
    (
        "network-interface-given",
        _profile("networkProfile", {"networkInterfaces": [{"id": "x"}]}),
        "network",
    ),
]


@pytest.mark.parametrize(("case", "mutate", "sentence"), CASES, ids=[c[0] for c in CASES])
async def test_a_bad_machine_body_is_refused_with_its_sentence(
    cloud: FastAPI,
    cloud_settings: Settings,
    vm_box: FakeBox,
    case: str,
    mutate: Mutate,
    sentence: str,
) -> None:
    bad = body([])
    mutate(bad)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", bad)
    assert refused.value.code == "InvalidRequestContent"
    assert sentence in refused.value.message
    assert vm_box.boxes == {}


async def test_a_good_machine_body_is_accepted_with_its_disks(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    status, payload = await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    assert status == 201
    assert payload["properties"]["hardwareProfile"] == {"vmSize": "Standard_B1s"}


@pytest.mark.parametrize(
    ("images", "sentence"),
    [
        ("not json", "is not valid JSON"),
        ('["Canonical/0001/22_04"]', "must map text names to text image names"),
        ('{"Canonical/0001/22_04": 5}', "must map text names to text image names"),
    ],
)
async def test_an_image_map_that_is_not_a_text_map_is_unavailable(
    cloud: FastAPI,
    cloud_settings: Settings,
    vm_box: FakeBox,
    monkeypatch: pytest.MonkeyPatch,
    images: str,
    sentence: str,
) -> None:
    options: dict[str, Any] = {
        "_env_file": None,
        "cloud_azure_vms": True,
        "cloud_azure_vms_images": images,
    }
    settings = AzureContainersSettings(**options)
    monkeypatch.setattr(route, "azure_containers_settings", lambda: settings)
    monkeypatch.setattr(vms, "azure_containers_settings", lambda: settings)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body([]))
    assert refused.value.status == 503
    assert sentence in refused.value.message


async def test_a_size_whose_cores_the_limit_refuses_is_a_bad_request(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    """The container limit on cores is read from the driver, so a machine that needs more is
    refused with the driver's sentence."""
    limits = ContainerSettings(
        cloud_run_containers=True,
        container_max_memory_mb=16384,
        container_total_memory_mb=65536,
        container_max_cpus=1,
        container_total_cpus=32,
        container_max_pids=512,
        container_max_disk_mb=10240,
        container_total_disk_mb=200000,
    )
    small = FakeBox(settings=limits)
    run.use_driver(cast(ContainerDriver, small))
    bigger = body([])
    bigger["properties"]["hardwareProfile"] = {"vmSize": "Standard_B2s"}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-2", bigger)
    assert refused.value.code == "InvalidRequestContent"
    assert small.boxes == {}


async def test_a_machine_with_a_computer_name_and_an_empty_network_profile_is_accepted(
    cloud: FastAPI, cloud_settings: Settings, vm_box: FakeBox
) -> None:
    good = body([])
    good["properties"]["osProfile"] = {"computerName": "web-1"}
    good["properties"]["networkProfile"] = {"networkInterfaces": []}
    status, payload = await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", good)
    assert status == 201
    assert payload["properties"]["osProfile"] == {"computerName": "web-1"}


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["vm_box"]

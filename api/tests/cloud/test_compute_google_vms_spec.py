"""Units of a Compute Engine machine's body: what is built, what is refused with a sentence, and
what a machine's spec needs from the driver's limits. No database and no network are used here."""

import copy
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_vms_spec as spec
from app.cloud.compute.settings_google_vms import GoogleVmsSettings
from app.cloud.containers import ContainerSettings

ZONE = "us-central1-a"
IMAGES = '{"debian-12": "local/debian:12", "family/ubuntu": "local/ubuntu"}'
CFG = GoogleVmsSettings(google_vms_enabled=True, google_vms_images=IMAGES, google_vms_zones=ZONE)
BOOT = {
    "boot": True,
    "initializeParams": {
        "sourceImage": "projects/debian-cloud/global/images/family/debian-12",
        "diskSizeGb": 1,
    },
}
EXTRA = {"boot": False, "initializeParams": {"diskSizeGb": 1}}


def base(**extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "web-1",
        "machineType": f"zones/{ZONE}/machineTypes/e2-small",
        "disks": [copy.deepcopy(BOOT)],
    }
    body.update(extra)
    return body


def refused_status(body: dict[str, Any]) -> int:
    with pytest.raises(Refused) as refused:
        spec.clean_instance(body, ZONE, CFG)
    return refused.value.status


def test_a_plain_body_is_cleaned_to_the_stored_form() -> None:
    clean = spec.clean_instance(base(description="x" * 3000, status="RUNNING"), ZONE, CFG)
    assert clean.body["machineType"] == f"zones/{ZONE}/machineTypes/e2-small"
    assert clean.body["description"] == "x" * 2048
    assert clean.machine_type == "e2-small"
    assert clean.image == "local/debian:12"
    assert clean.disk_mb == 1024
    assert "status" not in clean.body


def test_a_family_image_is_found_by_its_family_name() -> None:
    body = base()
    body["disks"][0]["initializeParams"]["sourceImage"] = "projects/x/global/images/family/ubuntu"
    assert spec.clean_instance(body, ZONE, CFG).image == "local/ubuntu"


def test_the_disk_size_is_capped_by_the_configured_disk() -> None:
    small = GoogleVmsSettings(google_vms_images=IMAGES, google_vms_disk_mb=512)
    assert spec.clean_instance(base(), ZONE, small).disk_mb == 512
    unset = copy.deepcopy(base())
    del unset["disks"][0]["initializeParams"]["diskSizeGb"]
    assert spec.clean_instance(unset, ZONE, CFG).disk_mb == CFG.google_vms_disk_mb


def test_a_zero_disk_size_takes_the_default_size() -> None:
    body = base()
    body["disks"][0]["initializeParams"]["diskSizeGb"] = 0
    assert spec.clean_instance(body, ZONE, CFG).disk_mb == min(10 * 1024, CFG.google_vms_disk_mb)


def test_the_image_map_reads_only_a_json_object_of_text() -> None:
    assert spec.image_map(GoogleVmsSettings(google_vms_images="  ")) == {}
    assert spec.image_map(GoogleVmsSettings(google_vms_images="not json")) == {}
    assert spec.image_map(GoogleVmsSettings(google_vms_images="[]")) == {}
    mixed = GoogleVmsSettings(google_vms_images='{"a": 1, "b": "local/b"}')
    assert spec.image_map(mixed) == {"b": "local/b"}


@pytest.mark.parametrize(
    "change",
    [
        lambda b: b.pop("machineType"),
        lambda b: b.update(machineType=f"zones/{ZONE}/machineTypes/bogus-9"),
        lambda b: b.update(disks=None),
        lambda b: b.update(disks=[]),
        lambda b: b.update(disks=["boot"]),
        lambda b: b["disks"][0].update(boot=False),
        lambda b: b["disks"][0].update(source="x"),
        lambda b: b["disks"][0].update(initializeParams="x"),
        lambda b: b["disks"][0]["initializeParams"].update(extra=1),
        lambda b: b["disks"][0]["initializeParams"].update(diskSizeGb=-1),
        lambda b: b["disks"][0]["initializeParams"].pop("sourceImage"),
        lambda b: b["disks"][0]["initializeParams"].update(sourceImage="projects/x/images/nope"),
        lambda b: b["disks"].extend([EXTRA] * 5),
        lambda b: b["disks"].append("not a disk"),
        lambda b: b["disks"].append({**EXTRA, "boot": True}),
        lambda b: b["disks"].append({**EXTRA, "mode": "READ_ONLY"}),
        lambda b: b["disks"].append({**EXTRA, "autoDelete": False}),
        lambda b: b["disks"].append({**EXTRA, "initializeParams": "x"}),
        lambda b: b["disks"].append({**EXTRA, "initializeParams": {"sourceImage": "x"}}),
        lambda b: b["disks"].append({"initializeParams": {"diskSizeGb": True}}),
        lambda b: b["disks"].append({"initializeParams": {"diskSizeGb": 0}}),
        lambda b: b["disks"].append({"initializeParams": {"diskSizeGb": 2000}}),
        lambda b: b.update(networkInterfaces={"x": 1}),
        lambda b: b.update(networkInterfaces=[{}] * 9),
        lambda b: b.update(networkInterfaces=["nic"]),
        lambda b: b.update(networkInterfaces=[{"network": "n", "ipv6": "x"}]),
        lambda b: b.update(labels=[1]),
        lambda b: b.update(labels={f"k{i}": "v" for i in range(65)}),
        lambda b: b.update(labels={"Upper": "v"}),
        lambda b: b.update(labels={"ok": 1}),
        lambda b: b.update(metadata="x"),
        lambda b: b.update(metadata={"items": "x"}),
        lambda b: b.update(metadata={"items": [], "extra": 1}),
        lambda b: b.update(metadata={"items": ["x"]}),
        lambda b: b.update(metadata={"items": [{"key": "k"}]}),
        lambda b: b.update(metadata={"items": [{"key": "k", "value": "v" * 300_000}]}),
        lambda b: b.update(tags={"items": [f"t{i}" for i in range(65)]}),
        lambda b: b.update(tags={"items": [1]}),
        lambda b: b.update(tags="web"),
        lambda b: b.update(deletionProtection="false"),
        lambda b: b.update(name="1-bad"),
        lambda b: b.update(unknownKey=1),
    ],
)
def test_a_body_that_is_not_built_or_not_well_formed_is_refused(change: Any) -> None:
    body = base()
    change(body)
    assert refused_status(body) == 400


@pytest.mark.parametrize(
    "extra",
    [
        {"scheduling": {}},
        {"serviceAccounts": []},
        {"networkInterfaces": [{"accessConfigs": [{"type": "ONE_TO_ONE_NAT"}]}]},
    ],
)
def test_a_feature_that_is_not_built_is_refused_as_later(extra: dict[str, Any]) -> None:
    assert refused_status(base(**extra)) == 501


def test_the_read_only_keys_are_dropped_and_the_flags_are_kept() -> None:
    body = base(
        kind="compute#instance",
        labels={"env": "dev"},
        metadata={"items": [{"key": "a", "value": "b"}]},
        tags={"items": ["web"]},
        networkInterfaces=[{"network": "default", "subnetwork": "sub"}],
        deletionProtection=True,
    )
    clean = spec.clean_instance(body, ZONE, CFG)
    assert clean.body["labels"] == {"env": "dev"}
    assert clean.body["metadata"] == {"a": "b"}
    assert clean.body["tags"] == ["web"]
    assert clean.body["networkInterfaces"] == [{"network": "default", "subnetwork": "sub"}]
    assert clean.body["deletionProtection"] is True
    assert "kind" not in clean.body


def test_an_extra_disk_is_a_volume_of_the_box() -> None:
    body = base(disks=[copy.deepcopy(BOOT), {**EXTRA, "autoDelete": True}])
    clean = spec.clean_instance(body, ZONE, CFG)
    assert len(clean.body["disks"]) == 2
    volumes = spec.volume_sizes("box", clean.body)
    assert volumes == {"box-d1": 1024}
    assert spec.volume_mounts(volumes) == {"box-d1": "/mnt/disks/d1"}


def test_a_machine_that_the_driver_limits_refuse_is_a_bad_request() -> None:
    clean = spec.clean_instance(base(), ZONE, CFG)
    limits = ContainerSettings(
        cloud_run_containers=True, container_max_memory_mb=1024, container_total_memory_mb=65536
    )
    with pytest.raises(Refused) as refused:
        spec.spec_of("proj-one", ZONE, "web-1", clean, limits, CFG)
    assert refused.value.status == 400


def test_a_machine_that_the_limits_allow_gets_its_box_spec() -> None:
    clean = spec.clean_instance(base(), ZONE, CFG)
    limits = ContainerSettings(
        cloud_run_containers=True, container_max_memory_mb=4096, container_total_memory_mb=65536
    )
    box = spec.spec_of("proj-one", ZONE, "web-1", clean, limits, CFG)
    assert box.name == spec.driver_name("proj-one", ZONE, "web-1")
    assert (box.cpus, box.memory_mb, box.image) == (0.5, 2048, "local/debian:12")


def test_the_zones_are_split_and_blank_ones_dropped() -> None:
    assert spec.zones_of(GoogleVmsSettings(google_vms_zones=f" {ZONE} , ,europe-west1-b,")) == [
        ZONE,
        "europe-west1-b",
    ]


def test_a_machine_type_is_described_with_its_shared_cpu_flag() -> None:
    small = spec.machine_type_json("e2-small", ZONE, "proj-one")
    assert small["isSharedCpu"] is True
    assert small["guestCpus"] == 1
    medium = spec.machine_type_json("e2-medium", ZONE, "proj-one")
    assert medium["isSharedCpu"] is False
    assert medium["memoryMb"] == 4096

"""OCI Compute instances: the launch rules, the shapes, the image map and the routes."""

import json
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import oracle_vms
from app.cloud.compute import oracle_vms_calls as calls
from app.cloud.compute.oracle_vms_spec import (
    MAX_HOSTNAME,
    MAX_METADATA_BYTES,
    clean_launch,
    clean_tags,
    driver_name,
    image_map,
    image_of,
    shape_json,
)
from app.cloud.compute.settings_oracle_vms import OracleVmsSettings

IMAGE = "ocid1.image.oc1..abc"


def cfg() -> OracleVmsSettings:
    return OracleVmsSettings(
        oracle_vms_enabled=True, oracle_vms_images=json.dumps({IMAGE: "local/img:1"})
    )


def launch(**changes: Any) -> dict[str, Any]:
    base = {
        "compartmentId": "ocid1.compartment.oc1..c",
        "displayName": "vm-1",
        "shape": "VM.Standard.E4.Flex",
        "shapeConfig": {"ocpus": 2, "memoryInGBs": 8},
        "imageId": IMAGE,
        "createVnicDetails": {"subnetId": "ocid1.subnet.oc1..s"},
    }
    base.update(changes)
    return base


def test_a_valid_launch_gives_the_cpus_memory_and_local_image() -> None:
    checked = clean_launch(launch(), cfg())
    assert (checked.cpus, checked.memory_mb, checked.image) == (2, 8192, "local/img:1")
    assert checked.config["vnic"] == {"subnetId": "ocid1.subnet.oc1..s"}


@pytest.mark.parametrize(
    "changes",
    [
        {"shape": "VM.Standard2.1"},
        {"ipxeScript": "x"},
        {"bogus": 1},
        {"createVnicDetails": {"subnetId": "s", "assignPublicIp": True}},
        {"shapeConfig": {"ocpus": 9, "memoryInGBs": 8}},
        {"shapeConfig": {"ocpus": 2, "memoryInGBs": 0}},
        {"imageId": "ocid1.image.oc1..other"},
        {"sourceDetails": {"sourceType": "bootVolume"}},
    ],
)
def test_launches_that_are_not_built_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        clean_launch(launch(**changes), cfg())


def test_a_bad_image_map_is_no_images() -> None:
    assert image_map(OracleVmsSettings(oracle_vms_images="[]")) == {}
    with pytest.raises(Refused):
        image_of("ocid1.image.oc1..nope", cfg())


def test_shape_list_and_tags_and_driver_name() -> None:
    assert shape_json("VM.Standard.E4.Flex")["shape"] == "VM.Standard.E4.Flex"
    freeform, defined = clean_tags({"freeformTags": {"a": "b"}})
    assert freeform == {"a": "b"} and defined == {}
    assert driver_name("ocid1.instance.oc1..x").startswith("oci-")


def test_routes_claim_core_but_not_the_registry_address() -> None:
    assert oracle_vms.matches("/20160918/instances", "", {})
    assert not oracle_vms.matches("/20160918/container/repositories", "", {})
    assert isinstance(oracle_vms._later("/vnicAttachments"), Refused)


def test_the_image_map_is_empty_unless_it_is_a_json_object_of_text() -> None:
    assert image_map(OracleVmsSettings(oracle_vms_images="  ")) == {}
    assert image_map(OracleVmsSettings(oracle_vms_images="not json")) == {}
    mixed = json.dumps({IMAGE: "local/img:1", "ocid1.image.oc1..n": 3})
    assert image_map(OracleVmsSettings(oracle_vms_images=mixed)) == {IMAGE: "local/img:1"}


@pytest.mark.parametrize(
    "changes",
    [
        {"shapeConfig": {"ocpus": 2, "memoryInGBs": 8, "extra": 1}},
        {"shapeConfig": {"ocpus": 2, "memoryInGBs": 9999}},
        {"shape": 5},
        {"displayName": "x" * 256},
        {"metadata": {"a": 1}},
        {"metadata": {"a": "x" * (MAX_METADATA_BYTES + 1)}},
        {"createVnicDetails": {"bogus": 1}},
        {"createVnicDetails": {"hostnameLabel": "x" * (MAX_HOSTNAME + 1)}},
        {"sourceDetails": {"sourceType": "image", "extra": 1}},
        {"sourceDetails": {"imageId": "ocid1.image.oc1..other"}},
    ],
)
def test_more_launches_that_are_not_built_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        clean_launch(launch(**changes), cfg())


def test_a_launch_without_a_vnic_has_no_subnet() -> None:
    body = launch()
    del body["createVnicDetails"]
    assert clean_launch(body, cfg()).config["vnic"] == {}


def test_the_boot_disk_is_the_default_or_the_size_asked_up_to_the_limit() -> None:
    default = clean_launch(launch(), cfg())
    assert default.disk_mb == cfg().oracle_vms_disk_mb
    named = clean_launch(launch(sourceDetails={"sourceType": "image"}), cfg())
    assert named.disk_mb == cfg().oracle_vms_disk_mb
    roomy = OracleVmsSettings(
        oracle_vms_enabled=True,
        oracle_vms_images=json.dumps({IMAGE: "local/img:1"}),
        oracle_vms_disk_mb=8192,
    )
    four = clean_launch(
        launch(sourceDetails={"sourceType": "image", "bootVolumeSizeInGBs": 4}), roomy
    )
    assert four.disk_mb == 4096
    huge = clean_launch(
        launch(sourceDetails={"sourceType": "image", "bootVolumeSizeInGBs": 64}), roomy
    )
    assert huge.disk_mb == 8192


def test_a_path_outside_the_compute_names_is_not_claimed() -> None:
    assert not oracle_vms.matches("/20160918/users", "", {})
    assert oracle_vms.matches("/20160918/shapes", "", {})


def test_the_settings_are_read_once_and_a_test_can_clear_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(calls, "_SETTINGS", None)
    assert calls.settings().oracle_vms_enabled is False
    assert calls.settings() is calls.settings()

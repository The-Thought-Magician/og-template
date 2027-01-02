"""Compute Engine machines: the body rules, the machine types, the image map, the driver names and
the routes."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_vms
from app.cloud.compute.google_vms_spec import (
    clean_instance,
    driver_name,
    image_map,
    labels_of,
    last_part,
    machine_type_of,
    metadata_of,
    tags_of,
    zones_of,
)
from app.cloud.compute.settings_google_vms import GoogleVmsSettings

IMAGES = '{"debian-12": "local/debian:12"}'


def cfg() -> GoogleVmsSettings:
    return GoogleVmsSettings(google_vms_enabled=True, google_vms_images=IMAGES)


def body(**changes: object) -> dict:
    base = {
        "name": "web-1",
        "machineType": "zones/us-central1-a/machineTypes/e2-small",
        "disks": [
            {
                "boot": True,
                "initializeParams": {
                    "sourceImage": "projects/debian-cloud/global/images/family/debian-12",
                    "diskSizeGb": 10,
                },
            }
        ],
    }
    base.update(changes)
    return base


def test_a_valid_body_becomes_a_machine_with_its_image_and_disk() -> None:
    clean = clean_instance(body(), "us-central1-a", cfg())
    assert clean.machine_type == "e2-small"
    assert clean.image == "local/debian:12"
    assert clean.disk_mb == 2048  # the 10 GB boot disk is capped at the configured disk size
    assert clean.body["machineType"] == "zones/us-central1-a/machineTypes/e2-small"


@pytest.mark.parametrize(
    "extra",
    [{"scheduling": {}}, {"shieldedInstanceConfig": {}}, {"serviceAccounts": []}, {"bogus": 1}],
)
def test_fields_not_built_are_refused_by_name(extra: dict[str, object]) -> None:
    with pytest.raises(Refused):
        clean_instance(body(**extra), "us-central1-a", cfg())


def test_an_external_ip_is_refused() -> None:
    nics = [{"network": "default", "accessConfigs": [{"type": "ONE_TO_ONE_NAT"}]}]
    with pytest.raises(Refused):
        clean_instance(body(networkInterfaces=nics), "us-central1-a", cfg())


def test_an_image_that_is_not_configured_is_refused() -> None:
    disks = [{"boot": True, "initializeParams": {"sourceImage": "projects/x/global/images/other"}}]
    with pytest.raises(Refused):
        clean_instance(body(disks=disks), "us-central1-a", cfg())


def test_two_disks_and_a_bad_name_are_refused() -> None:
    with pytest.raises(Refused):
        clean_instance(body(disks=[body()["disks"][0], body()["disks"][0]]), "us-central1-a", cfg())
    with pytest.raises(Refused):
        clean_instance(body(name="Bad_Name"), "us-central1-a", cfg())


def test_machine_types_are_found_by_their_last_part() -> None:
    url = "https://www.googleapis.com/compute/v1/projects/p/zones/z/machineTypes/e2-micro"
    assert machine_type_of(url) == "e2-micro"
    assert last_part("a/b/") == "b"
    with pytest.raises(Refused):
        machine_type_of("zones/z/machineTypes/nope")
    with pytest.raises(Refused):
        machine_type_of(None)


def test_the_image_map_is_empty_for_a_value_that_is_not_an_object() -> None:
    assert image_map(GoogleVmsSettings()) == {}
    assert image_map(GoogleVmsSettings(google_vms_images="[1, 2]")) == {}
    assert image_map(GoogleVmsSettings(google_vms_images="not json")) == {}
    assert image_map(cfg()) == {"debian-12": "local/debian:12"}


def test_zones_and_driver_names_are_short_and_fixed() -> None:
    assert zones_of(GoogleVmsSettings(google_vms_zones=" a-1 , b-2 ,")) == ["a-1", "b-2"]
    name = driver_name("p-one", "us-central1-a", "web-1")
    assert name.startswith("gce-") and len(name) == 28
    assert driver_name("p-one", "us-central1-a", "web-1") == name
    assert driver_name("p-one", "us-central1-a", "web-2") != name


def test_labels_tags_and_metadata_are_checked() -> None:
    assert labels_of({"env": "dev"}) == {"env": "dev"}
    with pytest.raises(Refused):
        labels_of({"Env": "dev"})
    assert tags_of({"items": ["web"]}) == ["web"]
    with pytest.raises(Refused):
        tags_of({"items": [1]})
    assert metadata_of({"items": [{"key": "a", "value": "b"}]}) == {"a": "b"}
    with pytest.raises(Refused):
        metadata_of({"items": [{"key": "a"}]})


def test_routes_claim_only_the_compute_v1_project_paths() -> None:
    assert google_vms.matches("/compute/v1/projects/p/zones/z/instances", "", {})
    assert not google_vms.matches("/v2/projects/p/locations/l/services", "", {})

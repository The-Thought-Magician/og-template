"""What a container group, a Container App and a machine may be. Pure checks: no Docker, no network,
no database."""

import copy
import json
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_aca_spec import clean_app, ingress_port, plan_app
from app.cloud.compute.azure_containers_aci_spec import clean_group, container_ports, plan_group
from app.cloud.compute.azure_vms_spec import (
    clean_machine,
    image_map,
    machine_from_row,
    plan_machine,
)
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from app.cloud.containers import ContainerSettings

SUB = "0f6c1b2a-3d4e-4f50-8a6b-7c8d9e0f1a2b"
ENV_ID = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/env1"
IMAGES = json.dumps({"canonical/ubuntu/24_04": "ubuntu:24.04"})


def app_settings(**kw: Any) -> AzureContainersSettings:
    return AzureContainersSettings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


def driver_settings(**kw: Any) -> ContainerSettings:
    return ContainerSettings(_env_file=None, cloud_run_containers=True, **kw)  # pyright: ignore[reportCallIssue]


def group_body(**props: Any) -> dict[str, Any]:
    container = {
        "name": "app",
        "properties": {
            "image": "alpine:3",
            "command": ["sleep", "60"],
            "ports": [{"port": 80}],
            "environmentVariables": [
                {"name": "MODE", "value": "x"},
                {"name": "TOKEN", "secureValue": "s3cret"},
            ],
            "resources": {"requests": {"cpu": 1.0, "memoryInGB": 1.0}},
        },
    }
    base: dict[str, Any] = {
        "osType": "Linux",
        "restartPolicy": "Never",
        "containers": [container],
        "ipAddress": {"type": "Private", "ports": [{"protocol": "TCP", "port": 80}]},
    }
    base.update(props)
    return {"location": "westeurope", "properties": base}


def refused_code(call: Any) -> str:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code


def test_group_takes_secret_values_out_of_the_body() -> None:
    clean, secrets = clean_group(group_body(), app_settings())
    assert secrets == {"TOKEN": "s3cret"}
    assert "s3cret" not in json.dumps(clean)
    env = clean["properties"]["containers"][0]["properties"]["environmentVariables"]
    assert {"name": "TOKEN", "secure": True} in env


def test_group_exposes_its_container_port() -> None:
    clean, _ = clean_group(group_body(), app_settings())
    assert container_ports(clean) == [80]


def test_group_plan_uses_the_size_and_the_secret() -> None:
    clean, secrets = clean_group(group_body(), app_settings())
    plan = plan_group("web", clean, secrets, {"80": 20000}, app_settings(), driver_settings())
    assert plan.spec.memory_mb == 1024
    assert plan.spec.cpus == 1.0
    assert plan.spec.ports == {80: 20000}
    assert plan.spec.env == {"MODE": "x", "TOKEN": "s3cret"}
    assert plan.spec.command == ("sleep", "60")
    assert plan.volumes == {}


def test_group_refuses_several_containers() -> None:
    body = group_body()
    body["properties"]["containers"].append(copy.deepcopy(body["properties"]["containers"][0]))
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_group_refuses_public_address() -> None:
    body = group_body(ipAddress={"type": "Public", "ports": [{"protocol": "TCP", "port": 80}]})
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


@pytest.mark.parametrize("policy", [None, "Always", "OnFailure"])
def test_group_needs_restart_policy_never(policy: Any) -> None:
    body = group_body()
    if policy is None:
        del body["properties"]["restartPolicy"]
    else:
        body["properties"]["restartPolicy"] = policy
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


@pytest.mark.parametrize(
    "key", ["identity", "zones", "extensions", "diagnostics", "priority", "dnsConfig"]
)
def test_group_refuses_features_not_built(key: str) -> None:
    body = group_body(**{key: "spot" if key == "priority" else {}})
    refused_code(lambda: clean_group(body, app_settings()))


def test_group_refuses_limits_that_differ_from_requests() -> None:
    body = group_body()
    body["properties"]["containers"][0]["properties"]["resources"]["limits"] = {
        "cpu": 2.0,
        "memoryInGB": 1.0,
    }
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_group_refuses_memory_above_the_driver_limit() -> None:
    body = group_body()
    body["properties"]["containers"][0]["properties"]["resources"]["requests"]["memoryInGB"] = 4.0
    clean, secrets = clean_group(body, app_settings())
    with pytest.raises(Refused):
        plan_group("web", clean, secrets, {"80": 20000}, app_settings(), driver_settings())


def test_group_empty_volume_is_mounted_and_sized() -> None:
    body = group_body(volumes=[{"name": "data", "emptyDir": {}}])
    body["properties"]["containers"][0]["properties"]["volumeMounts"] = [
        {"name": "data", "mountPath": "/data"}
    ]
    clean, secrets = clean_group(body, app_settings())
    plan = plan_group("web", clean, secrets, {"80": 20000}, app_settings(), driver_settings())
    assert plan.volumes == {"web-data": 1024}
    assert plan.spec.mounts == {"web-data": "/data"}


def test_group_refuses_azure_file_volume() -> None:
    body = group_body(volumes=[{"name": "data", "azureFile": {}}])
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_group_refuses_read_only_mount() -> None:
    body = group_body(volumes=[{"name": "data", "emptyDir": {}}])
    body["properties"]["containers"][0]["properties"]["volumeMounts"] = [
        {"name": "data", "mountPath": "/d", "readOnly": True}
    ]
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_group_refuses_a_bad_name_before_the_driver() -> None:
    clean, secrets = clean_group(group_body(), app_settings())
    with pytest.raises(Refused):
        plan_group("Bad_Name", clean, secrets, {"80": 20000}, app_settings(), driver_settings())


def app_body(**template_extra: Any) -> dict[str, Any]:
    template: dict[str, Any] = {
        "containers": [
            {
                "name": "api",
                "image": "nginx:1",
                "resources": {"cpu": 0.5, "memory": "1Gi"},
                "env": [{"name": "A", "value": "1"}, {"name": "DB", "secretRef": "db"}],
            }
        ],
        "scale": {"minReplicas": 1, "maxReplicas": 1},
    }
    template.update(template_extra)
    config = {
        "ingress": {"external": False, "targetPort": 8080},
        "secrets": [{"name": "db", "value": "pw"}],
    }
    return {
        "location": "westeurope",
        "properties": {"environmentId": ENV_ID, "configuration": config, "template": template},
    }


def test_app_takes_secret_values_out_and_plans_the_ingress_port() -> None:
    clean, secrets = clean_app(app_body(), app_settings())
    assert secrets == {"db": "pw"}
    assert "pw" not in json.dumps(clean)
    assert ingress_port(clean) == [8080]
    plan = plan_app("api", clean, secrets, {"8080": 20001}, app_settings(), driver_settings())
    assert plan.spec.memory_mb == 1024
    assert plan.spec.cpus == 0.5
    assert plan.spec.ports == {8080: 20001}
    assert plan.spec.env == {"A": "1", "DB": "pw"}


@pytest.mark.parametrize(("text", "mb"), [("512Mi", 512), ("1Gi", 1024), ("0.5Gi", 512)])
def test_app_memory_text_becomes_mb(text: str, mb: int) -> None:
    body = app_body()
    body["properties"]["template"]["containers"][0]["resources"]["memory"] = text
    clean, secrets = clean_app(body, app_settings())
    assert (
        plan_app(
            "api", clean, secrets, {"8080": 20001}, app_settings(), driver_settings()
        ).spec.memory_mb
        == mb
    )


def test_app_refuses_bad_memory_text() -> None:
    body = app_body()
    body["properties"]["template"]["containers"][0]["resources"]["memory"] = "1G"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_public_ingress() -> None:
    body = app_body()
    body["properties"]["configuration"]["ingress"]["external"] = True
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_several_containers() -> None:
    body = app_body()
    body["properties"]["template"]["containers"].append(
        {"name": "two", "image": "x", "resources": {"cpu": 0.5, "memory": "1Gi"}}
    )
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_scale_above_one_and_scaling_rules() -> None:
    body = app_body(scale={"minReplicas": 0, "maxReplicas": 3})
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body(scale={"minReplicas": 1, "maxReplicas": 1, "rules": []})
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_a_secret_reference_with_no_secret() -> None:
    body = app_body()
    body["properties"]["configuration"]["secrets"] = []
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_a_volume_that_is_not_empty_dir() -> None:
    body = app_body(volumes=[{"name": "share", "storageType": "AzureFile"}])
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_a_second_revision_mode() -> None:
    body = app_body()
    body["properties"]["configuration"]["activeRevisionsMode"] = "Multiple"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_app_refuses_identity_and_registries() -> None:
    body = app_body()
    body["identity"] = {"type": "SystemAssigned"}
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body()
    body["properties"]["configuration"]["registries"] = [{"server": "x"}]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def vm_body(size: str = "Standard_B2s", **props: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "hardwareProfile": {"vmSize": size},
        "storageProfile": {
            "imageReference": {
                "publisher": "canonical",
                "offer": "ubuntu",
                "sku": "24_04",
                "version": "latest",
            },
            "osDisk": {"createOption": "FromImage"},
        },
        "osProfile": {"computerName": "box", "adminUsername": "dev"},
    }
    base.update(props)
    return {"location": "westeurope", "properties": base}


def test_machine_plan_takes_cpu_and_memory_from_its_size() -> None:
    settings = app_settings(cloud_azure_vms_images=IMAGES)
    machine = clean_machine(vm_body(), settings)
    assert machine.image == "ubuntu:24.04"
    # A B2s machine has 4 GB, so the driver's limits must allow that much for this test.
    limits = driver_settings(container_max_memory_mb=8192, container_total_memory_mb=8192)
    plan = plan_machine("box", machine, settings, limits)
    assert plan.spec.cpus == 2.0
    assert plan.spec.memory_mb == 4096
    assert plan.spec.image == "ubuntu:24.04"
    assert plan.spec.ports == {}
    assert plan.volumes == {}


def test_machine_round_trips_from_its_stored_body() -> None:
    settings = app_settings(cloud_azure_vms_images=IMAGES)
    machine = clean_machine(vm_body(), settings)
    again = machine_from_row(machine.body, settings)
    assert again.size == "Standard_B2s"
    assert again.image == "ubuntu:24.04"


def test_machine_without_an_image_map_is_refused() -> None:
    assert refused_code(lambda: clean_machine(vm_body(), app_settings())) == "InvalidParameter"


def test_machine_refuses_an_unknown_size() -> None:
    settings = app_settings(cloud_azure_vms_images=IMAGES)
    assert (
        refused_code(lambda: clean_machine(vm_body("Standard_Z99"), settings)) == "InvalidParameter"
    )


def test_machine_refuses_password_and_network_cards() -> None:
    settings = app_settings(cloud_azure_vms_images=IMAGES)
    body = vm_body()
    body["properties"]["osProfile"]["adminPassword"] = "pw"
    assert refused_code(lambda: clean_machine(body, settings)) == "InvalidRequestContent"
    body = vm_body(networkProfile={"networkInterfaces": [{"id": "/x"}]})
    assert refused_code(lambda: clean_machine(body, settings)) == "InvalidRequestContent"


def test_machine_refuses_attached_data_disks_and_spot() -> None:
    settings = app_settings(cloud_azure_vms_images=IMAGES)
    body = vm_body()
    body["properties"]["storageProfile"]["dataDisks"] = [
        {"lun": 0, "createOption": "Attach", "diskSizeGB": 1}
    ]
    assert refused_code(lambda: clean_machine(body, settings)) == "InvalidRequestContent"
    body = vm_body(priority="Spot")
    assert refused_code(lambda: clean_machine(body, settings)) == "InvalidRequestContent"


def test_image_map_refuses_broken_json() -> None:
    assert image_map(app_settings()) == {}
    with pytest.raises(Refused) as caught:
        image_map(app_settings(cloud_azure_vms_images="{not json"))
    assert caught.value.status == 503

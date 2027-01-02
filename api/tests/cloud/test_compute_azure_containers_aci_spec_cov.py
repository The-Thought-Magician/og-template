"""Each refusal of a container group's body, one test each, with the cloud's code and the
reason. Pure checks: no Docker, no network, no database."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_aci_spec import clean_group, container_ports, plan_group
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from tests.cloud.test_compute_azure_containers_spec import (
    app_settings,
    driver_settings,
    group_body,
    refused_code,
)


def container_of(body: dict[str, Any]) -> dict[str, Any]:
    return body["properties"]["containers"][0]


def test_a_group_needs_a_properties_object() -> None:
    body = {"location": "westeurope", "properties": "x"}
    code = refused_code(lambda: clean_group(body, app_settings()))
    assert code == "InvalidRequestContent"


@pytest.mark.parametrize("key", ["imageRegistryCredentials", "secretReferences"])
def test_registry_credentials_and_secret_references_are_refused_when_given(key: str) -> None:
    body = group_body(**{key: [{"name": "x"}]})
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_empty_registry_credentials_are_accepted_and_kept_empty() -> None:
    clean, _ = clean_group(group_body(imageRegistryCredentials=[]), app_settings())
    assert clean["properties"]["imageRegistryCredentials"] == []


def test_only_linux_groups_are_built() -> None:
    body = group_body(osType="Windows")
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_only_the_standard_sku_is_built() -> None:
    body = group_body(sku="Spot")
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


@pytest.mark.parametrize("volumes", ["data", [{"name": f"v{n}", "emptyDir": {}} for n in range(5)]])
def test_volumes_are_a_list_of_at_most_four(volumes: Any) -> None:
    body = group_body(volumes=volumes)
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_a_volume_is_an_object() -> None:
    body = group_body(volumes=["data"])
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_an_empty_volume_must_be_empty_and_not_in_memory() -> None:
    body = group_body(volumes=[{"name": "data", "emptyDir": {"medium": "Memory"}}])
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_an_address_is_an_object() -> None:
    body = group_body(ipAddress="10.0.0.1")
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_a_group_without_an_address_is_accepted_with_no_ports() -> None:
    body = group_body()
    del body["properties"]["ipAddress"]
    clean, _ = clean_group(body, app_settings())
    assert container_ports(clean) == []


def test_each_address_port_is_an_object() -> None:
    body = group_body(ipAddress={"type": "Private", "ports": ["80"]})
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_only_tcp_address_ports_are_built() -> None:
    body = group_body(ipAddress={"type": "Private", "ports": [{"protocol": "UDP", "port": 53}]})
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_each_container_is_an_object() -> None:
    body = group_body()
    body["properties"]["containers"] = ["app"]
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_each_container_needs_a_properties_object() -> None:
    body = group_body()
    body["properties"]["containers"][0]["properties"] = "x"
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_a_probe_or_a_security_context_is_refused_as_not_built() -> None:
    body = group_body()
    container_of(body)["properties"]["livenessProbe"] = {"exec": {"command": ["true"]}}
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_the_resources_need_requests() -> None:
    body = group_body()
    container_of(body)["properties"]["resources"] = None
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_the_requests_hold_only_cpu_and_memory() -> None:
    body = group_body()
    container_of(body)["properties"]["resources"]["requests"]["gpu"] = 1
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_limits_equal_to_the_requests_are_accepted() -> None:
    body = group_body()
    requests = container_of(body)["properties"]["resources"]["requests"]
    container_of(body)["properties"]["resources"]["limits"] = dict(requests)
    clean, _ = clean_group(body, app_settings())
    assert container_of(clean)["properties"]["resources"]["limits"] == requests


def test_the_environment_is_a_list() -> None:
    body = group_body()
    container_of(body)["properties"]["environmentVariables"] = "MODE"
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_each_environment_variable_is_an_object() -> None:
    body = group_body()
    container_of(body)["properties"]["environmentVariables"] = ["MODE=x"]
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_a_variable_has_a_value_or_a_secure_value_and_not_both() -> None:
    body = group_body()
    container_of(body)["properties"]["environmentVariables"] = [
        {"name": "TOKEN", "value": "a", "secureValue": "b"}
    ]
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_secure_values_are_capped_by_the_settings() -> None:
    body = group_body()
    container_of(body)["properties"]["environmentVariables"] = [
        {"name": "A", "secureValue": "1"},
        {"name": "B", "secureValue": "2"},
    ]
    settings = app_settings(cloud_azure_containers_max_secrets=1)
    assert refused_code(lambda: clean_group(body, settings)) == "QuotaExceeded"


def test_the_volume_mounts_are_a_list_of_objects() -> None:
    body = group_body()
    container_of(body)["properties"]["volumeMounts"] = "/data"
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"
    container_of(body)["properties"]["volumeMounts"] = ["/data"]
    assert refused_code(lambda: clean_group(body, app_settings())) == "InvalidRequestContent"


def test_a_mount_of_a_volume_the_group_does_not_have_is_refused_when_planned() -> None:
    body = group_body()
    container_of(body)["properties"]["volumeMounts"] = [{"name": "data", "mountPath": "/d"}]
    clean, secrets = clean_group(body, app_settings())
    with pytest.raises(Refused) as caught:
        plan_group("web", clean, secrets, {"80": 20000}, app_settings(), driver_settings())
    assert caught.value.code == "InvalidRequestContent"
    assert "is not in this group" in caught.value.message


def test_a_secure_variable_with_no_secret_value_is_refused_when_planned() -> None:
    clean, _ = clean_group(group_body(), app_settings())
    with pytest.raises(Refused) as caught:
        plan_group("web", clean, {}, {"80": 20000}, app_settings(), driver_settings())
    assert "secure value of TOKEN is missing" in caught.value.message


def test_a_group_with_no_address_plans_with_no_ports() -> None:
    body = group_body()
    del body["properties"]["ipAddress"]
    clean, secrets = clean_group(body, app_settings())
    plan = plan_group("web", clean, secrets, {}, app_settings(), driver_settings())
    assert plan.spec.ports == {}


def test_the_disk_size_of_the_settings_is_the_size_of_the_spec() -> None:
    settings: AzureContainersSettings = app_settings(cloud_azure_containers_disk_mb=64)
    clean, secrets = clean_group(group_body(), settings)
    plan = plan_group("web", clean, secrets, {"80": 20000}, settings, driver_settings())
    assert plan.spec.disk_mb == 64

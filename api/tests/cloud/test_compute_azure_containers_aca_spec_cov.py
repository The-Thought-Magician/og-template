"""What a Container App may be, checked by the pure functions before anything reaches the driver:
the top-level and property checks, the configuration and its secrets, the ingress, the template
with its scale, volumes and revision suffix, the container with its environment and mounts, and
the plan's refusal from the driver's limits. No Docker, no network, no database."""

import copy
from typing import Any

import pytest

from app.cloud.compute.azure_containers_aca_spec import clean_app, ingress_port, plan_app
from tests.cloud.test_compute_azure_containers_spec import (
    app_body,
    app_settings,
    driver_settings,
    refused_code,
)

EMPTY_DIR = {"name": "cache", "storageType": "EmptyDir"}


def _container(body: dict[str, Any]) -> dict[str, Any]:
    return body["properties"]["template"]["containers"][0]


def test_a_kind_is_refused_and_a_blank_one_is_not() -> None:
    body = app_body()
    body["kind"] = "functionapp"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body()
    body["kind"] = ""
    clean, _ = clean_app(body, app_settings())
    assert "kind" not in clean


def test_properties_must_be_an_object() -> None:
    body = app_body()
    body["properties"] = "not an object"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_only_the_consumption_workload_profile_is_built() -> None:
    body = app_body()
    body["properties"]["workloadProfileName"] = "Dedicated"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body["properties"]["workloadProfileName"] = "Consumption"
    clean_app(body, app_settings())


def test_the_configuration_must_be_an_object_and_its_secrets_must_be_objects() -> None:
    body = app_body()
    body["properties"]["configuration"] = "not an object"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body()
    body["properties"]["configuration"]["secrets"] = ["pw"]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_an_app_takes_no_more_secrets_than_the_setting_allows() -> None:
    body = app_body()
    body["properties"]["configuration"]["secrets"] = [
        {"name": "db", "value": "pw"},
        {"name": "api", "value": "key"},
    ]
    settings = app_settings(cloud_azure_containers_max_secrets=1)
    assert refused_code(lambda: clean_app(body, settings)) == "QuotaExceeded"


def test_an_app_without_ingress_has_no_port_to_plan() -> None:
    body = app_body()
    del body["properties"]["configuration"]["ingress"]
    clean, _ = clean_app(body, app_settings())
    assert "ingress" not in clean["properties"]["configuration"]
    assert ingress_port(clean) == []


@pytest.mark.parametrize(
    "ingress",
    [
        "not an object",
        {"external": False, "targetPort": 8080, "transport": "tcp"},
    ],
)
def test_the_ingress_must_be_an_object_with_a_built_transport(ingress: object) -> None:
    body = app_body()
    body["properties"]["configuration"]["ingress"] = ingress
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_the_template_must_be_an_object() -> None:
    body = app_body()
    body["properties"]["template"] = "not an object"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_the_scale_defaults_to_one_replica_and_must_be_an_object() -> None:
    body = app_body()
    del body["properties"]["template"]["scale"]
    clean, _ = clean_app(body, app_settings())
    assert clean["properties"]["template"]["scale"] == {"minReplicas": 1, "maxReplicas": 1}
    body = app_body()
    body["properties"]["template"]["scale"] = "one"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_an_empty_dir_volume_is_kept_and_its_mount_is_planned() -> None:
    body = app_body(volumes=[copy.deepcopy(EMPTY_DIR)])
    _container(body)["volumeMounts"] = [{"volumeName": "cache", "mountPath": "/cache"}]
    clean, secrets = clean_app(body, app_settings())
    template = clean["properties"]["template"]
    assert template["volumes"] == [EMPTY_DIR]
    plan = plan_app("api", clean, secrets, {"8080": 20001}, app_settings(), driver_settings())
    assert plan.volumes == {"api-cache": app_settings().cloud_azure_containers_disk_mb}
    assert plan.spec.mounts == {"api-cache": "/cache"}


def test_volumes_are_a_short_list_of_empty_dir_volumes() -> None:
    body = app_body(volumes="cache")
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body(volumes=[copy.deepcopy(EMPTY_DIR)] * 5)
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body(volumes=["cache"])
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body(volumes=[{"name": "cache"}])
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


@pytest.mark.parametrize(
    ("suffix", "kept"),
    [("v2", "v2"), ("Bad_Suffix", None), ("-leading", None)],
)
def test_a_revision_suffix_is_lower_case_letters_digits_and_dashes(
    suffix: str, kept: str | None
) -> None:
    body = app_body(revisionSuffix=suffix)
    if kept is None:
        assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    else:
        clean, _ = clean_app(body, app_settings())
        assert clean["properties"]["template"]["revisionSuffix"] == kept


def test_a_container_is_an_object_with_resources() -> None:
    body = app_body(containers=["nginx"])
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body()
    del _container(body)["resources"]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_environment_variables_are_objects_with_one_source() -> None:
    body = app_body()
    _container(body)["env"] = ["A=1"]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    body = app_body()
    _container(body)["env"] = [{"name": "A", "value": "1", "secretRef": "db"}]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_a_variable_with_no_value_is_empty() -> None:
    body = app_body()
    _container(body)["env"] = [{"name": "EMPTY"}]
    clean, secrets = clean_app(body, app_settings())
    assert _container(clean)["env"] == [{"name": "EMPTY", "value": ""}]
    plan = plan_app("api", clean, secrets, {"8080": 20001}, app_settings(), driver_settings())
    assert plan.spec.env == {"EMPTY": ""}


def test_volume_mounts_are_a_list_of_objects_that_name_a_volume_of_the_app() -> None:
    body = app_body(volumes=[copy.deepcopy(EMPTY_DIR)])
    _container(body)["volumeMounts"] = "/cache"
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    _container(body)["volumeMounts"] = ["/cache"]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    _container(body)["volumeMounts"] = [{"volumeName": "cache", "mountPath": "/c", "mode": "ro"}]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"
    _container(body)["volumeMounts"] = [{"volumeName": "absent", "mountPath": "/c"}]
    assert refused_code(lambda: clean_app(body, app_settings())) == "InvalidRequestContent"


def test_a_plan_refuses_a_container_the_driver_limits_refuse() -> None:
    body = app_body()
    _container(body)["resources"]["memory"] = "2Gi"
    clean, secrets = clean_app(body, app_settings())
    limits = driver_settings(container_max_memory_mb=1024)
    assert (
        refused_code(
            lambda: plan_app("api", clean, secrets, {"8080": 20001}, app_settings(), limits)
        )
        == "InvalidRequestContent"
    )

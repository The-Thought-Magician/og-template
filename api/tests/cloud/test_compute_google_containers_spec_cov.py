"""The template rules of Cloud Run: what each field may hold, and what is refused with its sentence.

Each test sends one bad or unusual field to the parser and checks the answer: the refusal's status
and the sentence, or the stored shape that a good field gives.
"""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_containers_spec as spec
from tests.cloud.test_compute_google_containers_units import gsettings, service_body

IMAGE = "docker.io/library/nginx:1.27"


def _container(**extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"image": IMAGE}
    item.update(extra)
    return item


def _template(**extra: Any) -> dict[str, Any]:
    template: dict[str, Any] = {"containers": [_container()]}
    template.update(extra)
    return template


def _parse_service(**extra: Any) -> spec.Parsed:
    return spec.parse_service(service_body(**extra), "web-00001-abc", gsettings())


def _refused(body: dict[str, Any], *, kind: str = "service") -> Refused:
    with pytest.raises(Refused) as refused:
        if kind == "service":
            spec.parse_service(body, "web-00001-abc", gsettings())
        elif kind == "worker_pool":
            spec.parse_worker_pool(body, "pool-00001-abc", gsettings())
        else:
            spec.parse_job(body, gsettings())
    return refused.value


def test_a_volume_that_is_not_an_object_is_refused_as_a_bad_request() -> None:
    body = service_body()
    body["template"]["volumes"] = ["data"]
    refused = _refused(body)
    assert refused.status == 400
    assert "A volume is an object." in refused.message


def test_a_job_template_that_is_not_an_object_is_refused() -> None:
    refused = _refused({"template": "x"}, kind="job")
    assert refused.status == 400
    assert "execution template is an object" in refused.message


def test_a_refused_template_field_with_an_empty_value_is_ignored() -> None:
    body = service_body()
    body["template"]["sandboxes"] = {}
    parsed = spec.parse_service(body, "web-00001-abc", gsettings())
    assert "sandboxes" not in parsed.template


@pytest.mark.parametrize("cpu", ["0", "1.5x", 2, "-1"])
def test_a_cpu_limit_must_be_a_positive_number_text(cpu: Any) -> None:
    body = service_body()
    body["template"]["containers"] = [_container(resources={"limits": {"cpu": cpu}})]
    refused = _refused(body)
    assert refused.status == 400
    assert "CPU limit must be a number" in refused.message


def test_a_cpu_and_memory_limit_are_read_as_given() -> None:
    parsed = _parse_service(
        template=_template(containers=[_container(resources={"limits": {"cpu": "0.5"}})])
    )
    assert parsed.container.cpus == 0.5
    assert parsed.container.memory_mb == spec.DEFAULT_MEMORY_MB


def test_limits_that_are_not_an_object_are_refused() -> None:
    body = service_body()
    body["template"]["containers"] = [_container(resources={"limits": "big"})]
    refused = _refused(body)
    assert refused.status == 400
    assert "limits must be an object" in refused.message


def test_more_environment_variables_than_the_cap_are_refused() -> None:
    env = [{"name": f"V{i}", "value": "1"} for i in range(spec.MAX_ENV + 1)]
    body = service_body()
    body["template"]["containers"] = [_container(env=env)]
    refused = _refused(body)
    assert refused.status == 400
    assert "Variables must be a list" in refused.message


def test_an_environment_variable_that_is_not_an_object_is_refused() -> None:
    body = service_body()
    body["template"]["containers"] = [_container(env=["A=1"])]
    refused = _refused(body)
    assert refused.status == 400
    assert "A variable must be an object" in refused.message


@pytest.mark.parametrize(
    "env",
    [
        [{"name": "1BAD", "value": "x"}],
        [{"value": "x"}],
        [{"name": "SAME", "value": "1"}, {"name": "SAME", "value": "2"}],
    ],
)
def test_an_environment_name_must_be_a_plain_name_and_unique(env: list[dict[str, Any]]) -> None:
    body = service_body()
    body["template"]["containers"] = [_container(env=env)]
    refused = _refused(body)
    assert refused.status == 400
    assert "variable name is unique" in refused.message


def test_environment_values_are_kept_by_name() -> None:
    parsed = _parse_service(
        template=_template(containers=[_container(env=[{"name": "MODE", "value": "prod"}])])
    )
    assert parsed.container.env == {"MODE": "prod"}


def test_an_empty_port_list_leaves_a_service_on_the_default_port() -> None:
    parsed = _parse_service(template=_template(containers=[_container(ports=[])]))
    assert parsed.container.port == spec.DEFAULT_PORT


def test_a_worker_pool_listens_on_no_port_even_when_a_port_is_sent() -> None:
    body = {"template": {"containers": [_container(ports=[])]}}
    parsed = spec.parse_worker_pool(body, "pool-00001-abc", gsettings())
    assert parsed.container.port is None


def test_a_container_that_is_not_an_object_is_refused() -> None:
    body = service_body()
    body["template"]["containers"] = ["nginx"]
    refused = _refused(body)
    assert refused.status == 400
    assert "A container is an object" in refused.message


@pytest.mark.parametrize("image", [5, "not an image!", ""])
def test_an_image_must_be_a_plain_name(image: Any) -> None:
    body = service_body()
    body["template"]["containers"] = [_container(image=image)]
    refused = _refused(body)
    assert refused.status == 400
    assert "needs an image name" in refused.message


def test_a_mount_path_must_be_absolute() -> None:
    body = service_body()
    body["template"]["volumes"] = [{"name": "data", "emptyDir": {}}]
    body["template"]["containers"] = [
        _container(volumeMounts=[{"name": "data", "mountPath": "data"}])
    ]
    refused = _refused(body)
    assert refused.status == 400
    assert "absolute path" in refused.message


def test_more_empty_folders_than_the_cap_are_refused_as_not_built() -> None:
    volumes = [{"name": f"d{i}", "emptyDir": {}} for i in range(3)]
    refused = _refused({**service_body(), "template": _template(volumes=volumes)})
    assert refused.status == 501
    assert "at most 2 empty folders" in refused.message


def test_volumes_that_are_not_a_list_are_refused_as_not_built() -> None:
    refused = _refused({**service_body(), "template": _template(volumes="data")})
    assert refused.status == 501


def test_a_volume_that_is_not_an_empty_folder_is_refused_as_not_built() -> None:
    volumes = [{"name": "bucket", "gcs": {"bucket": "b"}}]
    refused = _refused({**service_body(), "template": _template(volumes=volumes)})
    assert refused.status == 501
    assert refused.message == spec.VOLUME_TYPE


def test_a_volume_mount_naming_no_volume_is_refused() -> None:
    body = service_body()
    body["template"]["containers"] = [
        _container(volumeMounts=[{"name": "ghost", "mountPath": "/g"}])
    ]
    refused = _refused(body)
    assert refused.status == 400
    assert "names a volume that the template does not have" in refused.message


def test_an_empty_folder_that_nothing_mounts_is_refused() -> None:
    volumes = [{"name": "data", "emptyDir": {}}]
    refused = _refused({**service_body(), "template": _template(volumes=volumes)})
    assert refused.status == 400
    assert "not mounted" in refused.message


def test_a_null_scaling_is_stored_as_an_empty_scaling() -> None:
    parsed = _parse_service(scaling=None)
    assert parsed.body["scaling"] == {}


def test_a_service_scaling_keeps_its_minimum_and_maximum() -> None:
    parsed = _parse_service(scaling={"minInstanceCount": 1, "maxInstanceCount": 1})
    assert parsed.body["scaling"] == {"minInstanceCount": 1, "maxInstanceCount": 1}


def test_a_template_scaling_is_checked_and_kept() -> None:
    parsed = _parse_service(
        template=_template(scaling={"minInstanceCount": 0, "maxInstanceCount": 1})
    )
    assert parsed.template["scaling"] == {"minInstanceCount": 0, "maxInstanceCount": 1}


def test_a_worker_pool_scaling_is_checked_and_kept() -> None:
    body = {"template": _template(), "scaling": {"minInstanceCount": 1}}
    parsed = spec.parse_worker_pool(body, "pool-00001-abc", gsettings())
    assert parsed.body["scaling"] == {"minInstanceCount": 1, "maxInstanceCount": 1}


def test_a_service_cpu_autoscaling_is_refused_as_not_built() -> None:
    refused = _refused(
        {**service_body(), "scaling": {"cpuUtilization": 60}},
    )
    assert refused.status == 501
    assert refused.message == spec.SCALE_MODE


def test_a_worker_pool_cpu_scaling_is_refused_as_not_built() -> None:
    refused = _refused(
        {"template": _template(), "scaling": {"cpuScaling": True}}, kind="worker_pool"
    )
    assert refused.status == 501
    assert refused.message == spec.SCALE_MODE


def test_an_ingress_other_than_all_is_refused_as_not_built() -> None:
    refused = _refused({**service_body(), "ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY"})
    assert refused.status == 501
    assert refused.message == spec.INGRESS


def test_the_latest_traffic_target_is_kept_as_latest() -> None:
    parsed = _parse_service(
        traffic=[{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]
    )
    assert parsed.traffic == [{"type": spec.LATEST, "percent": 100}]


def test_a_template_that_is_not_an_object_is_refused() -> None:
    refused = _refused({**service_body(), "template": "nginx"})
    assert refused.status == 400
    assert "template is an object" in refused.message


def test_a_template_with_no_containers_is_refused() -> None:
    refused = _refused({**service_body(), "template": {"containers": []}})
    assert refused.status == 400
    assert "needs one container" in refused.message


def test_a_volume_that_is_neither_an_empty_folder_nor_a_refused_kind_is_refused_as_not_built() -> (
    None
):
    volumes = [{"name": "data"}]
    refused = _refused({**service_body(), "template": _template(volumes=volumes)})
    assert refused.status == 501
    assert refused.message == spec.VOLUME_TYPE

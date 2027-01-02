"""Cloud Run containers: names, the spec checks, the values and the start and stop through a fake
driver.

No network, no Docker, no database and no clock: the driver is a fake that records its calls.
"""

from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.cloud.call import Refused
from app.cloud.compute import google_containers_names as names
from app.cloud.compute import google_containers_revisions as revisions
from app.cloud.compute import google_containers_runtime as runtime
from app.cloud.compute import google_containers_spec as spec
from app.cloud.compute import google_containers_values as values
from app.cloud.compute.settings_google_containers import GoogleContainersSettings
from app.cloud.containers import ContainerDriver, ContainerSettings, Started

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def gsettings(**kw: Any) -> GoogleContainersSettings:
    options: dict[str, Any] = {"_env_file": None, **kw}
    return GoogleContainersSettings(**options)


def csettings(**kw: Any) -> ContainerSettings:
    options: dict[str, Any] = {"_env_file": None, **kw}
    return ContainerSettings(**options)


def service_body(**extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"template": {"containers": [{"image": "docker.io/library/nginx:1.27"}]}}
    body.update(extra)
    return body


class FakeDriver:
    """Records every call the runtime makes, and hands out an ID per container."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def image_pull(self, ref: str) -> None:
        self.calls.append(("pull", ref))

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume", name, size_mb))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_rm", name))

    async def run(self, spec_: Any) -> Started:
        self.calls.append(("run", spec_.name, dict(spec_.ports), dict(spec_.mounts)))
        return Started(
            id=f"cid-{spec_.name}", name=spec_.name, network="net", ports=dict(spec_.ports)
        )

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))

    async def remove(self, ref: str) -> None:
        self.calls.append(("rm", ref))


# Names and paths


def test_split_path_cuts_the_verb_and_decodes_the_segments() -> None:
    segments, verb = names.split_path(
        "/v2/projects/p1/locations/us-central1/services/web:getIamPolicy"
    )
    assert segments == ["projects", "p1", "locations", "us-central1", "services", "web"]
    assert verb == "getIamPolicy"


def test_split_path_keeps_an_encoded_slash_inside_one_name() -> None:
    segments, _ = names.split_path("/v2/projects/p1/locations/l1/services/a%2Fb")
    assert segments[-1] == "a/b"


def test_location_verb_is_split_from_the_location() -> None:
    segments, verb = names.split_path("/v2/projects/p1/locations/l1:uploadSource")
    assert segments == ["projects", "p1", "locations", "l1"]
    assert verb == "uploadSource"


@pytest.mark.parametrize("value", ["", "Web", "1web", "web-", "a" * 64, "web_x"])
def test_service_ids_are_refused_unless_plain(value: str) -> None:
    with pytest.raises(Refused) as refused:
        names.check_id("service", value, "The ID")
    assert refused.value.status == 400


def test_a_plain_service_id_passes() -> None:
    assert names.check_id("service", "web-1", "The ID") == "web-1"


def test_container_names_fit_the_driver_and_differ_by_project() -> None:
    one = names.container_name("p1", "l1", "service", "a" * 40, 12)
    two = names.container_name("p2", "l1", "service", "a" * 40, 12)
    assert len(one) <= 36
    assert one != two
    assert names.volume_name(one, 1).endswith("-v1")
    assert len(names.volume_name(one, 3)) <= 40


def test_visibility_hides_a_name_from_reads_and_refuses_it_for_writes() -> None:
    assert names.visible("app-", "app-web")
    assert not names.visible(None, "app-web")
    names.check_visible("app-", "app-web", writing=True)
    with pytest.raises(Refused) as hidden:
        names.check_visible("app-", "other", writing=False)
    assert hidden.value.status == 404
    with pytest.raises(Refused) as refused:
        names.check_visible("app-", "other", writing=True)
    assert refused.value.status == 403


def test_an_operation_id_is_ours() -> None:
    assert names.OPERATION_ID.fullmatch(names.new_operation_id())
    assert not names.OPERATION_ID.fullmatch("run-xyz")


# Settings


def test_containers_stay_off_by_default() -> None:
    assert gsettings().google_containers_enabled is False
    assert gsettings().google_containers_images == []


def test_a_bad_image_prefix_stops_the_start() -> None:
    with pytest.raises(ValidationError):
        gsettings(google_containers_images=["docker.io/library/ok", "bad prefix;"])


def test_the_default_volume_size_must_fit_the_cap() -> None:
    with pytest.raises(ValidationError):
        gsettings(google_containers_volume_mb=1024, google_containers_max_volume_mb=512)


# Spec


def test_a_plain_service_is_accepted_with_defaults() -> None:
    parsed = spec.parse_service(service_body(), "web-00001-abc", gsettings())
    assert parsed.container.port == spec.DEFAULT_PORT
    assert parsed.container.cpus == spec.DEFAULT_CPU
    assert parsed.container.memory_mb == spec.DEFAULT_MEMORY_MB
    assert parsed.traffic == [{"type": spec.LATEST, "percent": 100}]
    assert parsed.revision_name == "web-00001-abc"


def test_a_named_port_and_limits_are_read() -> None:
    body = service_body()
    body["template"]["containers"][0].update(
        {
            "ports": [{"containerPort": 9000, "name": "http1"}],
            "resources": {"limits": {"cpu": "2", "memory": "1Gi"}},
            "env": [{"name": "MODE", "value": "prod"}],
        }
    )
    parsed = spec.parse_service(body, "web-00001-abc", gsettings())
    assert parsed.container.port == 9000
    assert parsed.container.memory_mb == 1024
    assert parsed.container.cpus == 2.0
    assert parsed.container.env == {"MODE": "prod"}


@pytest.mark.parametrize(
    "field,value",
    [
        ("serviceAccount", "svc@x"),
        ("vpcAccess", {"network": "n"}),
        ("timeout", "300s"),
        ("sessionAffinity", True),
        ("sandboxes", {"x": 1}),
        ("nodeSelector", {"accelerator": "gpu"}),
        ("annotations", {"a": "b"}),
        ("maxInstanceRequestConcurrency", 10),
    ],
)
def test_a_refused_template_field_names_what_is_not_built(field: str, value: Any) -> None:
    body = service_body()
    body["template"][field] = value
    with pytest.raises(Refused) as refused:
        spec.parse_service(body, "web-00001-abc", gsettings())
    assert refused.value.status == 501
    assert refused.value.message


def test_an_unknown_field_is_refused_as_unknown() -> None:
    with pytest.raises(Refused) as refused:
        spec.parse_service(service_body(bogus=1), "web-00001-abc", gsettings())
    assert refused.value.code == "INVALID_ARGUMENT"


def test_output_only_fields_are_ignored_on_input() -> None:
    body = service_body(
        name="projects/p/locations/l/services/web", uid="x", etag="y", uri="http://x"
    )
    parsed = spec.parse_service(body, "web-00001-abc", gsettings())
    assert "name" not in parsed.body and "uri" not in parsed.body


@pytest.mark.parametrize(
    "container",
    [
        {"image": "docker.io/library/nginx", "command": ["sh"]},
        {"image": "docker.io/library/nginx", "args": ["-c"]},
        {"image": "docker.io/library/nginx", "startupProbe": {"httpGet": {}}},
        {
            "image": "docker.io/library/nginx",
            "env": [{"name": "A", "valueSource": {"secretKeyRef": {}}}],
        },
        {"image": "docker.io/library/nginx", "resources": {"limits": {"gpu": "1"}}},
        {"image": "docker.io/library/nginx", "resources": {"cpuIdle": True}},
        {
            "image": "docker.io/library/nginx",
            "ports": [{"containerPort": 80}, {"containerPort": 81}],
        },
        {"image": "docker.io/library/nginx", "ports": [{"containerPort": 80, "name": "h2c"}]},
    ],
)
def test_a_container_feature_that_cannot_run_is_refused(container: dict[str, Any]) -> None:
    with pytest.raises(Refused) as refused:
        spec.parse_service({"template": {"containers": [container]}}, "web-00001-abc", gsettings())
    assert refused.value.status == 501


def test_two_containers_are_refused_as_sidecars_not_built() -> None:
    body = {"template": {"containers": [{"image": "a"}, {"image": "b"}]}}
    with pytest.raises(Refused) as refused:
        spec.parse_service(body, "web-00001-abc", gsettings())
    assert refused.value.status == 501


def test_a_memory_size_must_be_mi_or_gi() -> None:
    body = {
        "template": {"containers": [{"image": "a", "resources": {"limits": {"memory": "512M"}}}]}
    }
    with pytest.raises(Refused) as refused:
        spec.parse_service(body, "web-00001-abc", gsettings())
    assert refused.value.status == 400


def test_scaling_keeps_one_instance_and_refuses_more() -> None:
    assert spec.scaling_of({"minInstanceCount": 0, "maxInstanceCount": 1}, "service") == {
        "minInstanceCount": 0,
        "maxInstanceCount": 1,
    }
    with pytest.raises(Refused) as refused:
        spec.scaling_of({"maxInstanceCount": 5}, "service")
    assert refused.value.status == 501
    with pytest.raises(Refused):
        spec.scaling_of(
            {"minInstanceCount": 1, "maxInstanceCount": 0, "cpuUtilization": 0.5}, "service"
        )


def test_traffic_goes_to_one_target_at_full_percent() -> None:
    assert spec.traffic_of(None) == [{"type": spec.LATEST, "percent": 100}]
    assert spec.traffic_of(
        [{"type": spec.BY_REVISION, "revision": "web-00002-x", "percent": 100}]
    ) == [{"type": spec.BY_REVISION, "revision": "web-00002-x", "percent": 100}]
    for items in (
        [{"percent": 50}, {"percent": 50}],
        [{"type": spec.LATEST, "percent": 50}],
        [{"type": spec.LATEST, "percent": 100, "tag": "canary"}],
        [{"type": spec.BY_REVISION, "percent": 100}],
        [{"type": "SOMETHING", "percent": 100}],
    ):
        with pytest.raises(Refused):
            spec.traffic_of(items)


def test_an_empty_folder_is_mounted_and_sized() -> None:
    body = {
        "template": {
            "containers": [
                {"image": "a", "volumeMounts": [{"name": "scratch", "mountPath": "/scratch"}]}
            ],
            "volumes": [{"name": "scratch", "emptyDir": {"sizeLimit": "256Mi"}}],
        }
    }
    parsed = spec.parse_service(body, "web-00001-abc", gsettings())
    assert parsed.volumes == {"scratch": 256}
    assert parsed.container.mounts == {"scratch": "/scratch"}


def test_a_cloud_disk_or_memory_folder_is_refused() -> None:
    for volume in (
        {"name": "v", "secret": {"secret": "s"}},
        {"name": "v", "emptyDir": {"medium": "Memory"}},
        {"name": "v", "emptyDir": {"sizeLimit": "9999Gi"}},
    ):
        body = {"template": {"containers": [{"image": "a"}], "volumes": [volume]}}
        with pytest.raises(Refused):
            spec.parse_service(body, "web-00001-abc", gsettings())


def test_a_declared_folder_that_is_not_mounted_is_refused() -> None:
    body = {
        "template": {
            "containers": [{"image": "a"}],
            "volumes": [{"name": "scratch", "emptyDir": {}}],
        }
    }
    with pytest.raises(Refused) as refused:
        spec.parse_service(body, "web-00001-abc", gsettings())
    assert refused.value.status == 400


def test_a_job_template_takes_its_task_fields_and_refuses_a_run_token() -> None:
    body = {
        "template": {"taskCount": 2, "template": {"containers": [{"image": "a"}], "maxRetries": 1}}
    }
    parsed = spec.parse_job(body, gsettings())
    assert parsed.body["template"]["taskCount"] == 2
    with pytest.raises(Refused):
        spec.parse_job({"runExecutionToken": "t", **body}, gsettings())


def test_a_worker_pool_has_no_port_and_refuses_splits() -> None:
    parsed = spec.parse_worker_pool(
        {"template": {"containers": [{"image": "a"}]}}, "pool-00001-abc", gsettings()
    )
    assert parsed.container.port is None
    with pytest.raises(Refused):
        spec.parse_worker_pool({"instanceSplits": [{"percent": 100}]}, "pool", gsettings())


# Revision ids and values


def test_a_revision_name_must_start_with_the_service_name() -> None:
    assert revisions.revision_id_of("web", 1, "abcdef", None) == "web-00001-abc"
    assert revisions.revision_id_of("web", 1, "abcdef", "web-rollout") == "web-rollout"
    with pytest.raises(Refused):
        revisions.revision_id_of("web", 1, "abcdef", "other-1")


def test_an_etag_changes_with_the_body() -> None:
    assert values.etag_of({"a": 1}) == values.etag_of({"a": 1})
    assert values.etag_of({"a": 1}) != values.etag_of({"a": 2})


def test_a_service_uri_is_plain_http_on_loopback() -> None:
    assert values.uri_of(20005) == "http://127.0.0.1:20005"
    assert values.uri_of(None) == ""


# Runtime through the fake driver


async def test_start_pulls_makes_folders_and_runs_with_the_port_on_loopback() -> None:
    fake = FakeDriver()
    parsed = spec.parse_service(
        {
            "template": {
                "containers": [
                    {
                        "image": "docker.io/library/nginx",
                        "volumeMounts": [{"name": "s", "mountPath": "/s"}],
                    }
                ],
                "volumes": [{"name": "s", "emptyDir": {}}],
            }
        },
        "web-00001-abc",
        gsettings(),
    )
    running = await runtime.start(
        cast(ContainerDriver, fake),
        gsettings(google_containers_images=["docker.io/library/"]),
        csettings(cloud_run_containers=True),
        kind="service",
        project="p1",
        location="l1",
        resource_id="web",
        number=1,
        container=parsed.container,
        volumes=parsed.volumes,
        used_ports=set(),
    )
    assert running.port == 20000
    assert fake.calls[0] == ("pull", "docker.io/library/nginx")
    assert fake.calls[1][0] == "volume"
    assert fake.calls[-1][0] == "run"
    assert fake.calls[-1][2] == {8080: 20000}


async def test_a_failed_run_removes_the_folders_it_made() -> None:
    class Failing(FakeDriver):
        async def run(self, spec_: Any) -> Started:
            raise Refused("UNAVAILABLE", "down", 503)

    fake = Failing()
    parsed = spec.parse_service(
        {
            "template": {
                "containers": [
                    {
                        "image": "docker.io/library/nginx",
                        "volumeMounts": [{"name": "s", "mountPath": "/s"}],
                    }
                ],
                "volumes": [{"name": "s", "emptyDir": {}}],
            }
        },
        "web-00001-abc",
        gsettings(),
    )
    with pytest.raises(Refused):
        await runtime.start(
            cast(ContainerDriver, fake),
            gsettings(google_containers_images=["docker.io/library/"]),
            csettings(cloud_run_containers=True),
            kind="service",
            project="p1",
            location="l1",
            resource_id="web",
            number=1,
            container=parsed.container,
            volumes=parsed.volumes,
            used_ports=set(),
        )
    assert any(call[0] == "volume_rm" for call in fake.calls)


async def test_an_image_outside_the_allowed_prefixes_is_refused_before_any_pull() -> None:
    fake = FakeDriver()
    parsed = spec.parse_service(service_body(), "web-00001-abc", gsettings())
    with pytest.raises(Refused) as refused:
        await runtime.start(
            cast(ContainerDriver, fake),
            gsettings(),
            csettings(cloud_run_containers=True),
            kind="service",
            project="p1",
            location="l1",
            resource_id="web",
            number=1,
            container=parsed.container,
            volumes={},
            used_ports=set(),
        )
    assert refused.value.status == 400
    assert fake.calls == []


def test_the_containers_switch_must_be_on() -> None:
    with pytest.raises(Refused) as refused:
        runtime.check_enabled(
            gsettings(google_containers_enabled=True), csettings(cloud_run_containers=False)
        )
    assert "CLOUD_RUN_CONTAINERS" in refused.value.message


def test_no_free_port_is_a_refusal_not_an_overlap() -> None:
    small = csettings(cloud_run_containers=True, container_port_min=20000, container_port_max=20001)
    assert runtime.free_port({20000}, small) == 20001
    with pytest.raises(Refused) as refused:
        runtime.free_port({20000, 20001}, small)
    assert refused.value.status == 429

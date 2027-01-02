"""Oracle's container instances without a database: what a create asks, what is refused, the driver
steps of a box with a fake driver, and the JSON the cloud's model has. No Docker, no network."""

from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import oracle_containers_common as common
from app.cloud.compute import oracle_containers_parse as parse
from app.cloud.compute import oracle_containers_run as run
from app.cloud.compute import oracle_containers_views as view
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.compute.tables_oracle_containers import (
    CloudOciContainerInstance,
    CloudOciWorkRequest,
)
from app.cloud.containers import ContainerError, ContainerRefused, ContainerSettings, ContainerSpec
from app.cloud.containers.driver import Started
from app.cloud.containers.spec import NAME_RE

NOW = datetime(2027, 1, 1, 7, 28, tzinfo=UTC)
DRIVER = ContainerSettings(cloud_run_containers=True)
SETTINGS = OracleContainersSettings(oracle_containers_enabled=True)
INSTANCE = "ocid1.containerinstance.oc1..abcdef0123"


def body(**kw: Any) -> dict[str, Any]:
    """A create that this machine can do: one container, one empty volume, one shape."""
    base: dict[str, Any] = {
        "compartmentId": "ocid1.compartment.oc1..c",
        "displayName": "ci-web",
        "shape": parse.SHAPE,
        "shapeConfig": {"ocpus": 1, "memoryInGBs": 1},
        "volumes": [{"name": "data", "volumeType": "EMPTYDIR", "backingStore": "EMPTYDIR"}],
        "containers": [
            {
                "imageUrl": "alpine:3.20",
                "command": ["sleep", "1"],
                "environmentVariables": {"A": "1"},
                "volumeMounts": [{"mountPath": "/data", "volumeName": "data"}],
            }
        ],
    }
    base.update(kw)
    return base


def refusal(call: Any) -> Refused:
    with pytest.raises(Refused) as found:
        call()
    return found.value


def plan(**kw: Any) -> parse.Plan:
    return parse.create_plan(body(**kw), "pre-1234", DRIVER, SETTINGS)


def test_a_plain_create_makes_a_plan_in_the_cloud_names() -> None:
    made = plan()
    assert made.display_name == "ci-web"
    assert made.shape == parse.SHAPE
    assert made.container["imageUrl"] == "alpine:3.20"
    assert made.container["resourceConfig"] == {"vcpusLimit": 1.0, "memoryLimitInGBs": 1.0}
    assert made.config["containerRestartPolicy"] == "NEVER"
    assert made.config["gracefulShutdownTimeoutInSeconds"] == SETTINGS.oracle_containers_grace_s
    assert made.config["user"] == "65532:65532"
    assert made.volumes == [{"name": "data", "volumeType": "EMPTYDIR", "backingStore": "EMPTYDIR"}]


def test_a_missing_display_name_takes_the_default() -> None:
    made = parse.create_plan({**body(), "displayName": None}, "pre-9999", DRIVER, SETTINGS)
    assert made.display_name == "pre-9999"


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"vnics": [{"subnetId": "ocid1.subnet.oc1..s"}]}, "Virtual network cards"),
        ({"dnsConfig": {"nameservers": ["1.1.1.1"]}}, "Custom DNS settings"),
        ({"imagePullSecrets": [{"secretType": "BASIC"}]}, "Image pull secrets"),
        ({"faultDomain": "FAULT-DOMAIN-1"}, "Fault domains"),
        ({"containers": [{"imageUrl": "a"}, {"imageUrl": "b"}]}, "other than one container"),
        ({"volumes": [{"name": "c", "volumeType": "CONFIGFILE"}]}, "A volume of type CONFIGFILE"),
        (
            {"volumes": [{"name": "m", "volumeType": "EMPTYDIR", "backingStore": "MEMORY"}]},
            "backed by MEMORY",
        ),
        ({"containerRestartPolicy": "ALWAYS"}, "The restart policy ALWAYS"),
        ({"securityContext": {"securityContextType": "LINUX", "fsGroup": 1}}, "A file group"),
    ],
)
def test_what_this_machine_cannot_keep_is_refused_in_words(
    change: dict[str, Any], words: str
) -> None:
    error = refusal(lambda: plan(**change))
    assert error.code == "InvalidParameter"
    assert error.status == 400
    assert words in error.message


def test_an_unknown_shape_is_refused_with_the_local_one_named() -> None:
    error = refusal(lambda: plan(shape="CI.Standard.E4.Flex"))
    assert parse.SHAPE in error.message


def test_a_container_cannot_ask_for_more_than_the_shape_gives() -> None:
    bad = body()
    bad["containers"][0]["resourceConfig"] = {"vcpusLimit": 4}
    error = refusal(lambda: parse.create_plan(bad, "pre-1", DRIVER, SETTINGS))
    assert "vcpusLimit" in error.message


@pytest.mark.parametrize(
    "extra",
    [
        {"arguments": ["--x"]},
        {"workingDirectory": "/srv"},
        {"healthChecks": [{"name": "h"}]},
        {"isResourcePrincipalDisabled": False},
    ],
)
def test_container_parts_the_box_cannot_keep_are_refused(extra: dict[str, Any]) -> None:
    bad = body()
    bad["containers"][0].update(extra)
    assert refusal(lambda: parse.create_plan(bad, "pre-1", DRIVER, SETTINGS)).status == 400


def test_a_read_only_or_sub_path_mount_is_refused() -> None:
    bad = body()
    bad["containers"][0]["volumeMounts"] = [
        {"mountPath": "/data", "volumeName": "data", "isReadOnly": True}
    ]
    assert "read only" in refusal(lambda: parse.create_plan(bad, "pre-1", DRIVER, SETTINGS)).message


def test_a_mount_of_an_unknown_volume_is_refused() -> None:
    bad = body()
    bad["containers"][0]["volumeMounts"] = [{"mountPath": "/data", "volumeName": "nope"}]
    assert "nope" in refusal(lambda: parse.create_plan(bad, "pre-1", DRIVER, SETTINGS)).message


def test_run_as_user_and_group_become_the_spec_user() -> None:
    bad = body()
    bad["containers"][0]["securityContext"] = {
        "securityContextType": "LINUX",
        "runAsUser": 1000,
        "runAsGroup": 2000,
    }
    assert plan(**{"containers": bad["containers"]}).config["user"] == "1000:2000"


def test_capabilities_and_root_checks_are_refused() -> None:
    bad = body()
    bad["containers"][0]["securityContext"] = {
        "securityContextType": "LINUX",
        "capabilities": {"addCapabilities": ["NET_ADMIN"]},
    }
    assert (
        "capabilities" in refusal(lambda: parse.create_plan(bad, "pre-1", DRIVER, SETTINGS)).message
    )


def test_the_shape_config_is_bounded_by_the_driver() -> None:
    error = refusal(lambda: plan(shapeConfig={"ocpus": DRIVER.container_max_cpus + 1}))
    assert "ocpus" in error.message


def test_an_update_keeps_tags_it_does_not_name() -> None:
    changes = parse.update_changes({"displayName": "renamed"})
    assert changes == {"display_name": "renamed"}
    assert parse.update_changes({"freeformTags": {"a": "b"}}) == {"freeform_tags": {"a": "b"}}


def test_an_empty_update_name_is_refused() -> None:
    assert "displayName" in refusal(lambda: parse.update_changes({"displayName": ""})).message


def test_the_spec_maps_the_cloud_volume_names_to_the_short_names() -> None:
    made = plan()
    row = CloudOciContainerInstance(
        id=INSTANCE, container=made.container, config=made.config, volumes=made.volumes
    )
    spec = parse.spec_for(
        "ci-abcdef0123", row.container, row.config, {"data": "ci-abcdef0123-v0"}, SETTINGS
    )
    assert spec.mounts == {"ci-abcdef0123-v0": "/data"}
    assert spec.command == ("sleep", "1")
    assert spec.env == {"A": "1"}
    assert spec.memory_mb == 1024
    assert spec.cpus == 1.0


def test_the_driver_name_is_a_slice_of_the_id_and_fits_the_driver() -> None:
    name = run.base_name(INSTANCE)
    assert name == "ci-abcdef0123"
    assert NAME_RE.fullmatch(name)


class FakeBox:
    """Stands in for the driver: records its calls, and fails where a test asks it to."""

    def __init__(
        self,
        *,
        settings: ContainerSettings = DRIVER,
        run_error: Exception | None = None,
        remove_error: Exception | None = None,
    ) -> None:
        self.settings = settings
        self.calls: list[tuple[str, Any]] = []
        self.run_error = run_error
        self.remove_error = remove_error

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", (name, size_mb)))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))

    async def run(self, spec: ContainerSpec) -> Started:
        self.calls.append(("run", spec.name))
        if self.run_error is not None:
            raise self.run_error
        return Started(id="docker-1", name=spec.name, network="net", ports={})

    async def start(self, ref: str) -> None:
        self.calls.append(("start", ref))

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", (ref, grace_s)))

    async def remove(self, ref: str) -> None:
        self.calls.append(("remove", ref))
        if self.remove_error is not None:
            raise self.remove_error

    async def logs(self, ref: str, tail: int = 200) -> str:
        return f"log of {ref} last {tail}\n"


def row_for(made: parse.Plan) -> CloudOciContainerInstance:
    return CloudOciContainerInstance(
        id=INSTANCE,
        container_id="ocid1.container.oc1..c1",
        scope="ocid1.tenancy.oc1..t",
        display_name=made.display_name,
        compartment_id=made.compartment_id,
        availability_domain="",
        shape=made.shape,
        config=made.config,
        container=made.container,
        volumes=made.volumes,
        freeform_tags={},
        defined_tags={},
        lifecycle_state="CREATING",
        lifecycle_details="",
        driver_ref=None,
        created_at=NOW,
        updated_at=NOW,
    )


async def test_make_makes_the_volume_then_the_box_and_returns_its_id() -> None:
    box = FakeBox()
    row = row_for(plan())
    assert await run.make(box, row, SETTINGS) == "docker-1"  # type: ignore[arg-type]
    assert [call[0] for call in box.calls] == ["volume_create", "run"]
    assert box.calls[0][1] == ("ci-abcdef0123-v0", SETTINGS.oracle_containers_volume_mb)
    assert row.volumes[0]["short"] == "ci-abcdef0123-v0"


async def test_a_refused_box_removes_the_volumes_it_made_and_raises() -> None:
    box = FakeBox(run_error=ContainerRefused("The total memory is used up."))
    row = row_for(plan())
    with pytest.raises(ContainerRefused):
        await run.make(box, row, SETTINGS)  # type: ignore[arg-type]
    assert ("volume_remove", "ci-abcdef0123-v0") in box.calls


async def test_a_docker_failure_is_raised_and_the_row_keeps_no_volumes() -> None:
    box = FakeBox(run_error=ContainerError("Docker could not start the box."))
    row = row_for(plan())
    with pytest.raises(ContainerError):
        await run.make(box, row, SETTINGS)  # type: ignore[arg-type]
    assert row.volumes == []


async def test_a_box_over_the_driver_limits_is_refused_before_any_volume() -> None:
    box = FakeBox()
    row = row_for(plan())
    row.container = {
        **row.container,
        "resourceConfig": {"vcpusLimit": 2.0, "memoryLimitInGBs": 64.0},
    }
    with pytest.raises(ContainerRefused):
        await run.make(box, row, SETTINGS)  # type: ignore[arg-type]
    assert box.calls == []


async def test_start_stop_and_remove_return_the_sentence_of_a_failure() -> None:
    row = row_for(plan())
    row.driver_ref = "docker-1"
    box = FakeBox(remove_error=ContainerError("The box is busy."))
    assert await run.start(box, row) is None  # type: ignore[arg-type]
    assert await run.stop(box, row, 30) is None  # type: ignore[arg-type]
    assert ("stop", ("docker-1", 30)) in box.calls
    assert await run.remove(box, row) == "The box is busy."  # type: ignore[arg-type]


async def test_a_box_never_made_removes_only_its_volumes() -> None:
    box = FakeBox()
    row = row_for(plan())
    row.volumes = [
        {"name": "data", "volumeType": "EMPTYDIR", "backingStore": "EMPTYDIR", "short": "ci-x-v0"}
    ]
    assert await run.remove(box, row) is None  # type: ignore[arg-type]
    assert box.calls == [("volume_remove", "ci-x-v0")]


def test_the_instance_json_has_the_cloud_names_and_leaves_out_what_is_not_kept() -> None:
    row = row_for(plan())
    row.id = INSTANCE
    body_json = view.instance(row)
    assert body_json["lifecycleState"] == "CREATING"
    assert body_json["containers"][0]["containerId"] == "ocid1.container.oc1..c1"
    assert body_json["volumeCount"] == 1
    assert "faultDomain" not in body_json
    assert "dnsConfig" not in body_json
    assert body_json["timeCreated"] == "2027-01-01T07:28:00.000Z"


def test_the_container_summary_keeps_only_the_summary_fields() -> None:
    summary = view.container_summary(row_for(plan()))
    assert summary["imageUrl"] == "alpine:3.20"
    assert "command" not in summary
    assert "environmentVariables" not in summary


def test_the_shape_json_states_this_machines_limits() -> None:
    shape = view.shape(DRIVER)
    assert shape["name"] == parse.SHAPE
    assert shape["ocpuOptions"]["max"] == DRIVER.container_max_cpus
    assert shape["memoryOptions"]["maxInGBs"] == DRIVER.container_max_memory_mb / 1024


def with_container(**extra: Any) -> dict[str, Any]:
    change = body()
    change["containers"][0].update(extra)
    return change


INSTANCE_PARTS = [
    ({"shapeConfig": {"ocpus": "2"}}, "ocpus must be a number"),
    ({"securityContext": {"securityContextType": "WINDOWS"}}, "WINDOWS"),
    ({"securityContext": {"securityContextType": "LINUX", "fsGroup": 1}}, "file group"),
    (
        {"securityContext": {"securityContextType": "LINUX", "fsGroupChangePolicy": "ALWAYS"}},
        "file group",
    ),
    ({"containerRestartPolicy": "SOMETIMES"}, "containerRestartPolicy"),
    ({"containerRestartPolicy": "ON_FAILURE"}, "restart policy"),
    ({"volumes": "data"}, "volumes must be a list"),
    ({"volumes": [1]}, "Each volume must be an object"),
    ({"volumes": [{"name": "d", "volumeType": "NFS"}]}, "NFS"),
    ({"volumes": [{"name": "d", "volumeType": "EMPTYDIR", "backingStore": "BLOCK"}]}, "BLOCK"),
    ({"volumes": [{"name": "x" * 256, "volumeType": "EMPTYDIR"}]}, "too long"),
    (
        {
            "volumes": [
                {"name": "d", "volumeType": "EMPTYDIR"},
                {"name": "d", "volumeType": "EMPTYDIR"},
            ]
        },
        "same name",
    ),
    ({"containers": ["web"]}, "Each container must be an object"),
]

CONTAINER_PARTS = [
    ({"securityContext": {"securityContextType": "WINDOWS"}}, "WINDOWS"),
    (
        {"securityContext": {"securityContextType": "LINUX", "isRootFileSystemReadonly": True}},
        "read-only",
    ),
    ({"volumeMounts": "data"}, "volumeMounts must be a list"),
    ({"volumeMounts": [1]}, "Each volume mount must be an object"),
    ({"volumeMounts": [{"mountPath": "/d", "volumeName": "data", "subPath": "a"}]}, "sub path"),
    ({"resourceConfig": {"memoryLimitInGBs": 0.001}}, "memoryLimitInGBs"),
    ({"environmentVariables": {"A": 1}}, "string"),
    ({"command": "ls"}, "list of strings"),
    ({"command": [1]}, "list of strings"),
]


@pytest.mark.parametrize(("change", "words"), INSTANCE_PARTS)
def test_instance_parts_the_box_cannot_keep_are_refused_in_words(
    change: dict[str, Any], words: str
) -> None:
    error = refusal(lambda: parse.create_plan(body(**change), "pre-1", DRIVER, SETTINGS))
    assert error.status == 400
    assert words in error.message


@pytest.mark.parametrize(("extra", "words"), CONTAINER_PARTS)
def test_container_parts_the_box_cannot_keep_are_refused_in_words(
    extra: dict[str, Any], words: str
) -> None:
    error = refusal(lambda: parse.create_plan(with_container(**extra), "pre-1", DRIVER, SETTINGS))
    assert error.status == 400
    assert words in error.message


def test_the_memory_of_a_shape_defaults_to_two_gb_per_ocpu_within_the_driver() -> None:
    made = plan(shapeConfig={"ocpus": 1})
    assert made.config["shapeConfig"]["memoryInGBs"] == min(
        2.0, DRIVER.container_max_memory_mb / 1024
    )


def test_a_container_limit_of_memory_is_kept_when_it_is_in_range() -> None:
    made = plan(containers=with_container(resourceConfig={"memoryLimitInGBs": 1.0})["containers"])
    assert made.container["resourceConfig"]["memoryLimitInGBs"] == 1.0


def test_an_update_names_the_tags_it_changes() -> None:
    changes = parse.update_changes({"definedTags": {"ns": {"k": "v"}}})
    assert changes == {"defined_tags": {"ns": {"k": "v"}}}


def test_a_work_request_not_yet_started_has_no_start_or_finish_time() -> None:
    row = CloudOciWorkRequest(
        id="ocid1.containerinstancework.oc1..w",
        operation="CREATE_CONTAINER_INSTANCE",
        status="ACCEPTED",
        compartment_id="ocid1.compartment.oc1..c",
        resources=[],
        percent_complete=0.0,
        time_accepted=datetime(2027, 1, 1, tzinfo=UTC),
        time_started=None,
        time_finished=None,
    )
    shown = view.work(row)
    assert "timeStarted" not in shown
    assert "timeFinished" not in shown


def test_the_container_settings_are_read_once_and_default_to_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(common, "_SETTINGS", None)
    assert common.settings().oracle_containers_enabled is False
    assert common.settings() is common.settings()


def test_the_defaults_of_a_container_restart_security_volumes_and_mounts_are_kept() -> None:
    assert plan(containerRestartPolicy="NEVER").config["containerRestartPolicy"] == "NEVER"
    no_user = with_container(securityContext={"securityContextType": "LINUX"})
    assert parse.create_plan(no_user, "pre-1", DRIVER, SETTINGS).config["user"] == "65532:65532"
    bare = body()
    del bare["volumes"]
    bare["containers"][0].pop("volumeMounts")
    assert parse.create_plan(bare, "pre-1", DRIVER, SETTINGS).volumes == []

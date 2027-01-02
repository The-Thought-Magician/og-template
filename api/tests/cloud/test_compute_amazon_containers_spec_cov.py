"""The checked task definition and the overrides of a run (amazon_containers_spec.py), through the
server: a definition keeps the fields this machine serves, and refuses the rest by the limit it
breaks.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import Ecs, FakeDriver, add_boxes_key
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [
        {"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256},
    ],
    "cpu": "256",
    "memory": "256",
}


def _web(**container: Any) -> dict[str, Any]:
    """WEB with the given fields on its one container."""
    box = WEB["containerDefinitions"][0] | container
    return WEB | {"containerDefinitions": [box]}


@pytest.fixture
def driver() -> Iterator[FakeDriver]:
    fake = FakeDriver()
    use_driver(cast(ContainerDriver, fake))
    yield fake
    use_driver(None)


@pytest.fixture
async def boxes(cloud: object, aws: Aws, driver: FakeDriver) -> AsyncIterator[Ecs]:
    await add_boxes_key(cloud)
    yield Ecs(Aws(aws.http, "test-boxes", "test-boxes-secret"))


async def _refused_register(ecs: Ecs, box: dict[str, Any]) -> str:
    code, message = await ecs.refused("RegisterTaskDefinition", **_web(**box))
    assert code == "InvalidParameterException"
    return message


async def test_a_definition_keeps_its_command_log_and_ports(boxes: Ecs) -> None:
    made = await boxes.ok(
        "RegisterTaskDefinition",
        **_web(
            command=["sh", "-c", "echo hi"],
            logConfiguration={"logDriver": "json-file"},
            portMappings=[{"containerPort": 80}],
        ),
    )
    box = made["taskDefinition"]["containerDefinitions"][0]
    assert box["command"] == ["sh", "-c", "echo hi"]
    assert box["logConfiguration"] == {"logDriver": "json-file"}
    assert box["portMappings"][0]["containerPort"] == 80


async def test_a_log_driver_other_than_json_file_with_no_options_is_refused(boxes: Ecs) -> None:
    code, _ = await boxes.refused(
        "RegisterTaskDefinition",
        **_web(logConfiguration={"logDriver": "awslogs"}),
    )
    assert code == "UnsupportedFeatureException"
    code, _ = await boxes.refused(
        "RegisterTaskDefinition",
        **_web(logConfiguration={"logDriver": "json-file", "options": {"max-size": "1m"}}),
    )
    assert code == "UnsupportedFeatureException"


async def test_environment_must_be_a_list_of_named_text_variables(boxes: Ecs) -> None:
    message = await _refused_register(boxes, {"environment": "MODE=test"})
    assert message == "environment must be a list of at most 64 variables."
    message = await _refused_register(boxes, {"environment": [{"name": "A", "value": 1}] * 1})
    assert message == "A variable in environment needs a name and a value of text."
    message = await _refused_register(boxes, {"environment": ["MODE"]})
    assert message == "A variable in environment must be an object."
    message = await _refused_register(boxes, {"environment": [{"name": "A"}] * 65})
    assert message == "environment must be a list of at most 64 variables."


async def test_a_command_is_one_to_sixty_four_words(boxes: Ecs) -> None:
    message = await _refused_register(boxes, {"command": ["word"] * 65})
    assert message == "command must be a list of 1 to 64 words."
    message = await _refused_register(boxes, {"command": [1]})
    assert message == "command must be a list of 1 to 64 words."


async def test_port_mappings_are_at_most_eight_and_need_a_container_port(boxes: Ecs) -> None:
    message = await _refused_register(boxes, {"portMappings": [{"containerPort": 80}] * 9})
    assert message == "portMappings must be a list of at most 8 ports."
    message = await _refused_register(boxes, {"portMappings": [{"hostPort": 8080}]})
    assert message == "A port mapping needs a containerPort."
    message = await _refused_register(boxes, {"portMappings": ["80"]})
    assert message == "A port mapping must be an object."


async def test_task_level_size_wins_over_the_container_override_size(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    overrides = {
        "memory": "512",
        "containerOverrides": [
            {
                "name": "web",
                "command": ["echo", "over"],
                "environment": [{"name": "X", "value": "1"}],
                "cpu": 128,
                "memory": 384,
            }
        ],
    }
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", overrides=overrides)
    assert ran["failures"] == []
    spec = next(iter(driver.boxes.values())).spec
    assert spec.memory_mb == 512
    assert spec.command == ("echo", "over")
    assert spec.env == {"X": "1"}
    assert spec.cpus == 0.25


async def test_run_overrides_take_the_cpu_alone_and_one_container_only(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    ran = await boxes.ok(
        "RunTask", cluster="app-c", taskDefinition="app-web", overrides={"cpu": "512"}
    )
    assert ran["failures"] == []
    assert next(iter(driver.boxes.values())).spec.cpus == 0.5
    code, message = await boxes.refused(
        "RunTask",
        cluster="app-c",
        taskDefinition="app-web",
        overrides={"containerOverrides": [{"name": "web"}, {"name": "web"}]},
    )
    assert code == "InvalidParameterException"
    assert message == "containerOverrides holds the one container of the task."


async def test_a_run_override_names_the_one_container_of_the_task(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    code, _ = await boxes.refused(
        "RunTask",
        cluster="app-c",
        taskDefinition="app-web",
        overrides={"containerOverrides": [{"name": "other", "cpu": 64}]},
    )
    assert code == "InvalidParameterException"


async def test_two_tasks_cannot_hold_the_same_host_port(boxes: Ecs, driver: FakeDriver) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    fixed = _web(portMappings=[{"containerPort": 80, "hostPort": 8088}])
    await boxes.ok("RegisterTaskDefinition", **fixed)
    first = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    assert first["failures"] == []
    second = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    assert second["tasks"] == []
    assert second["failures"][0]["reason"] == "That host port is already in use by a task of ours."
    assert len(driver.boxes) == 1


async def test_a_run_override_with_only_a_name_keeps_the_task_command(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **_web(command=["sh", "-c", "run"]))
    ran = await boxes.ok(
        "RunTask",
        cluster="app-c",
        taskDefinition="app-web",
        overrides={"containerOverrides": [{"name": "web", "cpu": 0}]},
    )
    assert ran["failures"] == []
    spec = next(iter(driver.boxes.values())).spec
    assert spec.command == ("sh", "-c", "run")
    assert spec.env == {}

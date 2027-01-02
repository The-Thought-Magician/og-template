"""ECS tasks on this machine, through the server's own routes: the runs that a closed cluster, an
unserved field or a failed row refuse, the stops that a driver refuses or finds already gone, the
references that DescribeTasks reports as missing, and the filters of ListTasks. No Docker and no
network: the driver is the in-memory fake of amazon_containers_support.py."""

from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import add_key
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.tables_amazon_containers import EcsTask
from app.cloud.containers import ContainerDriver, ContainerError

from .amazon_containers_support import Ecs, FakeDriver, add_boxes_key
from .conftest import SECRET, Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [
        {
            "name": "web",
            "image": "nginx:1.27",
            "memory": 256,
            "cpu": 256,
            "portMappings": [{"containerPort": 80}],
        }
    ],
    "cpu": "256",
    "memory": "256",
}
MISSING = "MISSING"


class StubbornDriver(FakeDriver):
    """A driver that refuses every stop. Its containers are the ones of the driver it replaces, so a
    test sees whether a container is still there after the refusal."""

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The stop was refused.")


class SilentDriver(FakeDriver):
    """A driver whose exit code and log cannot be read, as for a container the driver lost."""

    async def wait(self, ref: str, timeout_s: int = 60) -> int:
        raise ContainerError("No exit code.")

    async def logs(self, ref: str, tail: int = 200) -> str:
        raise ContainerError("No log.")


@pytest.fixture
def driver() -> Iterator[FakeDriver]:
    fake = FakeDriver()
    use_driver(cast(ContainerDriver, fake))
    yield fake
    use_driver(None)


@pytest.fixture
async def boxes(cloud: FastAPI, aws: Aws, driver: FakeDriver) -> AsyncIterator[Ecs]:
    await add_boxes_key(cloud)
    yield Ecs(Aws(aws.http, "test-boxes", "test-boxes-secret"))


@pytest.fixture
async def owner(cloud: FastAPI, aws: Aws, driver: FakeDriver) -> AsyncIterator[Ecs]:
    """A key with an empty prefix may use every name, the default cluster too."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "test-owner", "test-owner-secret", container_prefix=""
        )
    yield Ecs(Aws(aws.http, "test-owner", "test-owner-secret"))


async def _cluster(ecs: Ecs, name: str = "app-c") -> None:
    await ecs.ok("CreateCluster", clusterName=name)


async def _web(ecs: Ecs, family: str = "app-web") -> None:
    await ecs.ok("RegisterTaskDefinition", **(WEB | {"family": family}))


def _task_id(arn: str) -> str:
    return arn.rsplit("/", 1)[-1]


async def test_a_run_in_a_cluster_the_key_may_not_use_is_refused(boxes: Ecs) -> None:
    await _web(boxes)
    code, _ = await boxes.refused("RunTask", cluster="other-c", taskDefinition="app-web")
    assert code == "ClusterNotFoundException"


async def test_the_default_cluster_is_made_on_the_first_run(owner: Ecs, driver: FakeDriver) -> None:
    await _web(owner, family="web")
    ran = await owner.ok("RunTask", taskDefinition="web")
    assert ran["tasks"][0]["clusterArn"].endswith(":cluster/default")
    listed = await owner.ok("ListClusters")
    assert any(arn.endswith(":cluster/default") for arn in listed["clusterArns"])
    assert len(driver.boxes) == 1


async def test_a_run_in_a_deleted_cluster_is_refused(boxes: Ecs) -> None:
    await _cluster(boxes)
    await _web(boxes)
    await boxes.ok("DeleteCluster", cluster="app-c")
    code, _ = await boxes.refused("RunTask", cluster="app-c", taskDefinition="app-web")
    assert code == "ClusterNotFoundException"


async def test_a_task_whose_row_cannot_be_kept_takes_its_container_with_it(
    boxes: Ecs, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The container is removed when its task row cannot be written, so nothing runs unrecorded."""
    await _cluster(boxes)
    await _web(boxes)
    original = AsyncSession.flush

    async def failing(self: AsyncSession, objects: Sequence[object] | None = None) -> None:
        if any(isinstance(item, EcsTask) for item in self.new):
            raise RuntimeError("the database is full")
        await original(self, objects)

    monkeypatch.setattr(AsyncSession, "flush", failing)
    status, data = await boxes.call("RunTask", cluster="app-c", taskDefinition="app-web")
    assert status == 500
    assert data["__type"] == "ServerException"
    assert driver.boxes == {}


async def test_fields_and_launch_types_this_machine_does_not_serve_are_refused(boxes: Ecs) -> None:
    await _cluster(boxes)
    await _web(boxes)
    base = {"cluster": "app-c", "taskDefinition": "app-web"}
    code, message = await boxes.refused("RunTask", **base, launchType="FARGATE")
    assert code == "UnsupportedFeatureException"
    assert message == "Only the EC2 launch type is served on this machine."
    code, _ = await boxes.refused("RunTask", **base, enableExecuteCommand=True)
    assert code == "UnsupportedFeatureException"
    code, _ = await boxes.refused("RunTask", **base, enableECSManagedTags=True)
    assert code == "UnsupportedFeatureException"
    code, message = await boxes.refused("RunTask", **base, propagateTags="SERVICE")
    assert code == "UnsupportedFeatureException"
    assert message == "Only propagateTags NONE or TASK_DEFINITION is served on this machine."


async def test_propagate_task_definition_tags_adds_the_definitions_tags(boxes: Ecs) -> None:
    await _cluster(boxes)
    team = {"key": "team", "value": "a"}
    await boxes.ok("RegisterTaskDefinition", **(WEB | {"tags": [team]}))
    ran = await boxes.ok(
        "RunTask",
        cluster="app-c",
        taskDefinition="app-web",
        propagateTags="TASK_DEFINITION",
        tags=[{"key": "env", "value": "test"}],
    )
    keys = {tag["key"]: tag["value"] for tag in ran["tasks"][0]["tags"]}
    assert keys == {"env": "test", "team": "a"}


async def test_a_stopped_task_keeps_the_reason_it_first_stopped_for(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    driver.exit_all()
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert described["tasks"][0]["lastStatus"] == "STOPPED"
    reason = described["tasks"][0]["stoppedReason"]
    again = await boxes.ok("StopTask", cluster="app-c", task=arn, reason="later")
    assert again["task"]["desiredStatus"] == "STOPPED"
    assert again["task"]["stoppedReason"] == reason


async def test_a_driver_that_refuses_a_stop_leaves_the_container_and_the_task_running(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    use_driver(cast(ContainerDriver, StubbornDriver(boxes=driver.boxes)))
    status, data = await boxes.call("StopTask", cluster="app-c", task=arn)
    assert status == 500
    assert data["__type"] == "ServerException"
    use_driver(cast(ContainerDriver, driver))
    assert len(driver.boxes) == 1
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert described["tasks"][0]["lastStatus"] == "RUNNING"


async def test_a_refused_stop_of_a_container_already_gone_marks_the_task_stopped(
    boxes: Ecs, driver: FakeDriver
) -> None:
    """When the container is no longer there, its exit code and log cannot be read, and the task
    is stopped all the same with the reason given."""
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    driver.boxes.clear()
    use_driver(cast(ContainerDriver, SilentDriver(boxes=driver.boxes)))
    stopped = await boxes.ok("StopTask", cluster="app-c", task=arn, reason="gone")
    task = stopped["task"]
    assert task["lastStatus"] == "STOPPED"
    assert task["stoppedReason"] == "gone"
    assert "exitCode" not in task["containers"][0]
    use_driver(cast(ContainerDriver, driver))


async def test_a_task_whose_container_gets_no_exit_code_or_log_is_still_listed_stopped(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    use_driver(cast(ContainerDriver, SilentDriver(boxes=driver.boxes)))
    driver.exit_all()
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert described["tasks"][0]["lastStatus"] == "STOPPED"
    assert "exitCode" not in described["tasks"][0]["containers"][0]
    use_driver(cast(ContainerDriver, driver))


async def test_a_task_is_shown_as_it_was_while_containers_are_off(
    boxes: Ecs, driver: FakeDriver
) -> None:
    """With containers off the driver is not asked, so a task that stopped stays RUNNING until
    they are on again."""
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    driver.exit_all()
    driver.settings.cloud_run_containers = False
    held = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert held["tasks"][0]["lastStatus"] == "RUNNING"
    driver.settings.cloud_run_containers = True
    seen = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert seen["tasks"][0]["lastStatus"] == "STOPPED"


async def test_a_task_without_a_start_time_is_shown_without_one(
    cloud: FastAPI, boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    async with cloud.state.sessions.begin() as session:
        row = await session.get(EcsTask, _task_id(arn))
        assert row is not None
        row.started_at = None
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[arn])
    assert "startedAt" not in described["tasks"][0]


async def test_describe_refuses_an_empty_list_and_more_than_a_hundred(boxes: Ecs) -> None:
    await _cluster(boxes)
    code, _ = await boxes.refused("DescribeTasks", cluster="app-c", tasks=[])
    assert code == "InvalidParameterException"
    code, _ = await boxes.refused("DescribeTasks", cluster="app-c", tasks=["0" * 32] * 101)
    assert code == "InvalidParameterException"


async def test_describe_lists_each_reference_that_is_not_a_task_here_as_missing(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _cluster(boxes, "app-d")
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    arn = ran["tasks"][0]["taskArn"]
    parts = arn.split(":")
    wrong_region = ":".join([*parts[:3], "mars-1", *parts[4:]])
    other_cluster = arn.replace("/app-c/", "/app-d/")
    as_instance = arn.replace(":task/", ":container-instance/")
    refs: list[Any] = ["", 7, wrong_region, as_instance, other_cluster, "0" * 32, arn]
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=refs)
    assert [task["taskArn"] for task in described["tasks"]] == [arn]
    missing = {failure["arn"]: failure["reason"] for failure in described["failures"]}
    assert set(missing) == {str(ref) for ref in refs[:-1]}
    assert set(missing.values()) == {MISSING}


async def test_stopping_a_task_that_is_not_there_is_refused(boxes: Ecs) -> None:
    await _cluster(boxes)
    code, message = await boxes.refused("StopTask", cluster="app-c", task="0" * 32)
    assert code == "InvalidParameterException"
    assert message == "The task was not found."


async def test_list_tasks_filters_by_family_starter_service_and_status(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    await _web(boxes, family="app-api")
    first = await boxes.ok(
        "RunTask",
        cluster="app-c",
        taskDefinition="app-web",
        startedBy="alice",
        group="service:svc-a",
    )
    second = await boxes.ok(
        "RunTask", cluster="app-c", taskDefinition="app-api", startedBy="bob", group=""
    )
    first_arn, second_arn = first["tasks"][0]["taskArn"], second["tasks"][0]["taskArn"]

    by_family = await boxes.ok("ListTasks", cluster="app-c", family="app-web")
    assert by_family["taskArns"] == [first_arn]
    by_starter = await boxes.ok("ListTasks", cluster="app-c", startedBy="bob")
    assert by_starter["taskArns"] == [second_arn]
    by_service = await boxes.ok("ListTasks", cluster="app-c", serviceName="svc-a")
    assert by_service["taskArns"] == [first_arn]
    by_status = await boxes.ok("ListTasks", cluster="app-c", desiredStatus="STOPPED")
    assert by_status["taskArns"] == []
    code, _ = await boxes.refused("ListTasks", cluster="app-c", desiredStatus="PENDING")
    assert code == "InvalidParameterException"
    code, message = await boxes.refused("ListTasks", cluster="app-c", launchType="FARGATE")
    assert code == "UnsupportedFeatureException"
    assert message == "Only the EC2 launch type is served on this machine."

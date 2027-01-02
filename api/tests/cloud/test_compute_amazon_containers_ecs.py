"""Amazon ECS on this machine, over the server's own routes, with a fake container driver.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py.
The background loop is not started, so nothing changes unless a test makes it change.
"""

from collections.abc import AsyncIterator, Iterator
from typing import cast

import pytest

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import OFF, Ecs, FakeDriver, add_boxes_key, add_plain_key, settings
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [
        {
            "name": "web",
            "image": "nginx:1.27",
            "memory": 256,
            "cpu": 256,
            "portMappings": [{"containerPort": 80}],
            "environment": [{"name": "MODE", "value": "test"}],
        }
    ],
    "cpu": "256",
    "memory": "256",
}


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


@pytest.fixture
async def plain(cloud: object, aws: Aws) -> Ecs:
    await add_plain_key(cloud)
    return Ecs(Aws(aws.http, "test-plain", "test-plain-secret"))


async def _cluster(ecs: Ecs, name: str = "app-c") -> str:
    made = await ecs.ok("CreateCluster", clusterName=name)
    return made["cluster"]["clusterArn"]


async def _web(ecs: Ecs) -> None:
    await ecs.ok("RegisterTaskDefinition", **WEB)


async def test_containers_are_off_by_default(boxes: Ecs) -> None:
    use_driver(cast(ContainerDriver, FakeDriver(settings=settings(cloud_run_containers=False))))
    await _web(boxes)
    await _cluster(boxes)
    code, message = await boxes.refused("RunTask", cluster="app-c", taskDefinition="app-web")
    assert code == "UnsupportedFeatureException"
    assert message == OFF


async def test_cluster_lifecycle_and_reuse_of_a_name(boxes: Ecs) -> None:
    arn = await _cluster(boxes)
    assert arn.endswith(":cluster/app-c")
    listed = await boxes.ok("ListClusters")
    assert listed["clusterArns"] == [arn]
    described = await boxes.ok("DescribeClusters", clusters=["app-c", "app-missing"])
    assert described["clusters"][0]["status"] == "ACTIVE"
    assert [failure["reason"] for failure in described["failures"]] == ["MISSING"]
    deleted = await boxes.ok("DeleteCluster", cluster="app-c")
    assert deleted["cluster"]["status"] == "INACTIVE"
    again = await boxes.ok("CreateCluster", clusterName="app-c")
    assert again["cluster"]["status"] == "ACTIVE"


async def test_a_key_sees_only_its_own_names(boxes: Ecs, plain: Ecs) -> None:
    code, _ = await plain.refused("CreateCluster", clusterName="app-c")
    assert code == "AccessDeniedException"
    code, _ = await boxes.refused("CreateCluster", clusterName="other")
    assert code == "AccessDeniedException"
    code, _ = await plain.refused("RegisterTaskDefinition", **WEB)
    assert code == "AccessDeniedException"


async def test_definition_revisions_and_deregister(boxes: Ecs) -> None:
    first = await boxes.ok("RegisterTaskDefinition", **WEB)
    assert first["taskDefinition"]["revision"] == 1
    assert first["taskDefinition"]["containerDefinitions"][0]["image"] == "nginx:1.27"
    second = await boxes.ok("RegisterTaskDefinition", **WEB)
    assert second["taskDefinition"]["revision"] == 2
    dropped = await boxes.ok("DeregisterTaskDefinition", taskDefinition="app-web:1")
    assert dropped["taskDefinition"]["status"] == "INACTIVE"
    listed = await boxes.ok("ListTaskDefinitions", familyPrefix="app-web")
    assert listed["taskDefinitionArns"][0].endswith("task-definition/app-web:2")
    families = await boxes.ok("ListTaskDefinitionFamilies")
    assert families["families"] == ["app-web"]


async def test_fields_this_machine_does_not_serve_are_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused(
        "RegisterTaskDefinition", **(WEB | {"volumes": [{"name": "v"}]})
    )
    assert code == "UnsupportedFeatureException"
    assert message == "volumes is not served on this machine."
    two = WEB | {"containerDefinitions": WEB["containerDefinitions"] * 2}
    code, message = await boxes.refused("RegisterTaskDefinition", **two)
    assert code == "UnsupportedFeatureException"
    assert "one container per task" in message
    host = WEB | {"networkMode": "host"}
    code, _ = await boxes.refused("RegisterTaskDefinition", **host)
    assert code == "UnsupportedFeatureException"
    not_essential = WEB | {
        "containerDefinitions": [WEB["containerDefinitions"][0] | {"essential": False}]
    }
    code, _ = await boxes.refused("RegisterTaskDefinition", **not_essential)
    assert code == "UnsupportedFeatureException"


async def test_run_and_stop_a_task(boxes: Ecs, driver: FakeDriver) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", count=2)
    assert ran["failures"] == []
    tasks = ran["tasks"]
    assert len(tasks) == 2
    ports = {
        tasks[0]["containers"][0]["networkBindings"][0]["hostPort"],
        tasks[1]["containers"][0]["networkBindings"][0]["hostPort"],
    }
    assert ports == {20000, 20001}
    assert len(driver.boxes) == 2
    spec = next(iter(driver.boxes.values())).spec
    assert spec.memory_mb == 256
    assert spec.cpus == 0.25
    assert spec.env == {"MODE": "test"}
    stopped = await boxes.ok("StopTask", cluster="app-c", task=tasks[0]["taskArn"], reason="test")
    assert stopped["task"]["lastStatus"] == "STOPPED"
    assert stopped["task"]["stoppedReason"] == "test"
    assert len(driver.boxes) == 1


async def test_a_container_that_is_gone_or_exited_shows_as_stopped(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _cluster(boxes)
    await _web(boxes)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", count=2)
    first, second = ran["tasks"][0]["taskArn"], ran["tasks"][1]["taskArn"]
    driver.boxes.popitem()
    driver.exit_all()
    described = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[first, second, "0" * 32])
    assert {task["lastStatus"] for task in described["tasks"]} == {"STOPPED"}
    reasons = {task["stoppedReason"] for task in described["tasks"]}
    assert "Essential container in task exited." in reasons
    assert described["failures"][0]["reason"] == "MISSING"


async def test_a_failed_start_is_listed_as_a_failure(boxes: Ecs, driver: FakeDriver) -> None:
    await _cluster(boxes)
    await _web(boxes)
    driver.fail_run = "That port is already in use on this machine."
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", count=1)
    assert ran["tasks"] == []
    assert ran["failures"][0]["reason"] == "That port is already in use on this machine."


async def test_a_root_user_is_refused_by_the_driver(boxes: Ecs) -> None:
    await _cluster(boxes)
    root = WEB | {"containerDefinitions": [WEB["containerDefinitions"][0] | {"user": "root"}]}
    await boxes.ok("RegisterTaskDefinition", **root)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", count=1)
    assert ran["failures"][0]["reason"] == "A container may not run as root."


async def test_a_client_token_gives_the_same_task(boxes: Ecs, driver: FakeDriver) -> None:
    await _cluster(boxes)
    await _web(boxes)
    first = await boxes.ok(
        "RunTask", cluster="app-c", taskDefinition="app-web", clientToken="same-1"
    )
    again = await boxes.ok(
        "RunTask", cluster="app-c", taskDefinition="app-web", clientToken="same-1"
    )
    assert first["tasks"][0]["taskArn"] == again["tasks"][0]["taskArn"]
    assert len(driver.boxes) == 1


async def test_list_tasks_pages(boxes: Ecs) -> None:
    await _cluster(boxes)
    await _web(boxes)
    await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web", count=3)
    page = await boxes.ok("ListTasks", cluster="app-c", maxResults=2)
    assert len(page["taskArns"]) == 2
    assert page["nextToken"] == "2"
    last = await boxes.ok("ListTasks", cluster="app-c", maxResults=2, nextToken="2")
    assert len(last["taskArns"]) == 1
    assert last["nextToken"] is None


async def test_services_keep_their_count(boxes: Ecs, driver: FakeDriver) -> None:
    await _cluster(boxes)
    await _web(boxes)
    made = await boxes.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=2,
    )
    assert made["service"]["runningCount"] == 2
    assert len(driver.boxes) == 2
    smaller = await boxes.ok("UpdateService", cluster="app-c", service="app-svc", desiredCount=1)
    assert smaller["service"]["runningCount"] == 1
    assert len(driver.boxes) == 1
    code, _ = await boxes.refused("DeleteService", cluster="app-c", service="app-svc")
    assert code == "InvalidParameterException"
    gone = await boxes.ok("DeleteService", cluster="app-c", service="app-svc", force=True)
    assert gone["service"]["status"] == "INACTIVE"
    assert driver.boxes == {}


async def test_tags_of_a_cluster(boxes: Ecs) -> None:
    arn = await _cluster(boxes)
    await boxes.ok("TagResource", resourceArn=arn, tags=[{"key": "team", "value": "a"}])
    listed = await boxes.ok("ListTagsForResource", resourceArn=arn)
    assert listed["tags"] == [{"key": "team", "value": "a"}]
    await boxes.ok("UntagResource", resourceArn=arn, tagKeys=["team"])
    assert (await boxes.ok("ListTagsForResource", resourceArn=arn))["tags"] == []


async def test_unknown_and_unserved_operations_are_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused("NoSuchOperation")
    assert code == "UnknownOperationException"
    assert message == "This ECS operation does not exist."
    code, message = await boxes.refused("CreateCapacityProvider", name="app-cp")
    assert code == "UnsupportedFeatureException"
    assert message.startswith(
        "CreateCapacityProvider is not served on this machine: capacity providers"
    )

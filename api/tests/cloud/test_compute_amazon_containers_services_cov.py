"""ECS services through the server (amazon_containers_services.py): the choices this machine
serves, the names a call may use, the count and the definition a service keeps, the delete of a
service with tasks, and the list of its services.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import OFF, Ecs, FakeDriver, add_boxes_key, settings
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [{"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256}],
    "cpu": "256",
    "memory": "256",
}
OTHER = WEB | {"family": "app-other"}
NAME_RULE = "A service name is letters, digits, dashes and underscores."
NOT_FOUND = "The service was not found."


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


async def _setup(ecs: Ecs, desired: int = 1) -> dict[str, Any]:
    """A cluster, the web definition and a service of the given count. Returns the service."""
    await ecs.ok("CreateCluster", clusterName="app-c")
    await ecs.ok("RegisterTaskDefinition", **WEB)
    made = await ecs.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=desired,
    )
    return cast(dict[str, Any], made["service"])


async def test_a_service_refuses_the_choices_this_machine_does_not_serve(boxes: Ecs) -> None:
    await _setup(boxes, desired=0)
    base = {"cluster": "app-c", "serviceName": "app-two", "taskDefinition": "app-web"}
    cases = [
        (
            {"propagateTags": "TASK_DEFINITION"},
            "Only propagateTags NONE is served on this machine.",
        ),
        (
            {"availabilityZoneRebalancing": "ENABLED"},
            "Only availability zone rebalancing DISABLED is served on this machine.",
        ),
        (
            {"enableExecuteCommand": True},
            "Execute command and ECS managed tags are not served on this machine.",
        ),
        (
            {"enableECSManagedTags": True},
            "Execute command and ECS managed tags are not served on this machine.",
        ),
        ({"launchType": "FARGATE"}, "Only the EC2 launch type is served on this machine."),
        (
            {"schedulingStrategy": "DAEMON"},
            "Only the REPLICA scheduling strategy is served on this machine.",
        ),
        (
            {"deploymentController": {"type": "CODE_DEPLOY"}},
            "Only the ECS deployment controller is served on this machine.",
        ),
        (
            {"deploymentController": "ECS"},
            "Only the ECS deployment controller is served on this machine.",
        ),
    ]
    for extra, message in cases:
        code, answer = await boxes.refused("CreateService", **(base | extra))
        assert code == "UnsupportedFeatureException", extra
        assert answer == message, extra


async def test_a_service_name_must_be_a_plain_name_this_key_may_use(boxes: Ecs) -> None:
    await _setup(boxes, desired=0)
    code, message = await boxes.refused(
        "CreateService", cluster="app-c", serviceName="bad name", taskDefinition="app-web"
    )
    assert (code, message) == ("InvalidParameterException", NAME_RULE)
    code, message = await boxes.refused(
        "CreateService", cluster="app-c", serviceName="other-svc", taskDefinition="app-web"
    )
    assert code == "AccessDeniedException"
    assert message == "This key may not use that service name."
    code, message = await boxes.refused(
        "CreateService", cluster="app-c", serviceName="app-svc", taskDefinition="app-web"
    )
    assert code == "InvalidParameterException"
    assert message == "A service with that name is already active in this cluster."


async def test_a_deleted_service_name_can_be_used_again(boxes: Ecs) -> None:
    await _setup(boxes, desired=1)
    await boxes.ok("DeleteService", cluster="app-c", service="app-svc", force=True)
    again = await boxes.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=1,
    )
    assert again["service"]["status"] == "ACTIVE"
    assert again["service"]["runningCount"] == 1


async def test_describe_finds_services_by_name_or_arn_and_lists_the_rest_as_failures(
    boxes: Ecs,
) -> None:
    made = await _setup(boxes, desired=1)
    by_name = await boxes.ok("DescribeServices", cluster="app-c", services=["app-svc"])
    assert by_name["services"][0]["serviceName"] == "app-svc"
    assert by_name["services"][0]["runningCount"] == 1
    by_arn = await boxes.ok("DescribeServices", cluster="app-c", services=[made["serviceArn"]])
    assert by_arn["services"][0]["serviceName"] == "app-svc"
    other_cluster = made["serviceArn"].replace("service/app-c/", "service/app-d/")
    out = await boxes.ok(
        "DescribeServices",
        cluster="app-c",
        services=[
            "app-missing",
            other_cluster,
            "arn:aws:ecs:us-east-1:000000000000:cluster/app-c",
            "bad name!",
            5,
        ],
    )
    assert out["services"] == []
    reasons = [failure["reason"] for failure in out["failures"]]
    assert reasons == ["MISSING"] * 5
    assert out["failures"][0]["arn"].endswith("service/app-c/app-missing")


async def test_describe_takes_between_one_and_ten_services(boxes: Ecs) -> None:
    await _setup(boxes, desired=0)
    code, message = await boxes.refused("DescribeServices", cluster="app-c", services=[])
    assert code == "InvalidParameterException"
    assert message == "Describe up to 10 services at a time."
    code, _ = await boxes.refused(
        "DescribeServices", cluster="app-c", services=[f"app-s{n}" for n in range(11)]
    )
    assert code == "InvalidParameterException"


async def test_without_containers_the_count_is_what_the_rows_say(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _setup(boxes, desired=1)
    driver.settings = settings(cloud_run_containers=False)
    described = await boxes.ok("DescribeServices", cluster="app-c", services=["app-svc"])
    assert described["services"][0]["runningCount"] == 1
    assert len(driver.boxes) == 1


async def test_an_update_changes_the_count_and_the_definition_it_is_given(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _setup(boxes, desired=1)
    code, message = await boxes.refused("UpdateService", cluster="app-c", service="nope")
    assert code == "ServiceNotFoundException"
    assert message == NOT_FOUND
    code, _ = await boxes.refused(
        "UpdateService", cluster="app-c", service="app-svc", desiredCount=101
    )
    assert code == "InvalidParameterException"
    await boxes.ok("RegisterTaskDefinition", **WEB)
    first_task = next(iter(driver.boxes))
    moved = await boxes.ok(
        "UpdateService", cluster="app-c", service="app-svc", taskDefinition="app-web:2"
    )
    assert moved["service"]["taskDefinition"].endswith("task-definition/app-web:2")
    assert first_task not in driver.boxes
    before_deploy = next(iter(driver.boxes))
    renewed = await boxes.ok(
        "UpdateService", cluster="app-c", service="app-svc", forceNewDeployment=True
    )
    assert renewed["service"]["runningCount"] == 1
    assert len(driver.boxes) == 1
    assert next(iter(driver.boxes)) != before_deploy
    code, _ = await boxes.refused(
        "UpdateService", cluster="app-c", service="app-svc", taskDefinition="app-missing"
    )
    assert code == "ClientException"


async def test_a_service_with_a_task_that_moved_definition_drops_that_task(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _setup(boxes, desired=1)
    await boxes.ok("RegisterTaskDefinition", **OTHER)
    ran = await boxes.ok(
        "RunTask", cluster="app-c", taskDefinition="app-other", group="service:app-svc"
    )
    assert ran["failures"] == []
    described = await boxes.ok("DescribeServices", cluster="app-c", services=["app-svc"])
    assert described["services"][0]["runningCount"] == 1
    gone = await boxes.ok(
        "DescribeTasks", cluster="app-c", tasks=[ran["tasks"][0]["taskArn"].rsplit("/", 1)[-1]]
    )
    assert gone["tasks"][0]["lastStatus"] == "STOPPED"
    assert gone["tasks"][0]["stoppedReason"] == "The service moved to a new task definition."


async def test_a_service_with_tasks_is_deleted_only_with_force_and_then_its_tasks_stop(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _setup(boxes, desired=1)
    code, message = await boxes.refused("DeleteService", cluster="app-c", service="app-svc")
    assert code == "InvalidParameterException"
    assert message == "The service has tasks: set its desired count to 0, or delete it with force."
    driver.settings = settings(cloud_run_containers=False)
    code, message = await boxes.refused(
        "DeleteService", cluster="app-c", service="app-svc", force=True
    )
    assert code == "UnsupportedFeatureException"
    assert message == OFF
    driver.settings = settings()
    gone = await boxes.ok("DeleteService", cluster="app-c", service="app-svc", force=True)
    assert gone["service"]["status"] == "INACTIVE"
    assert driver.boxes == {}
    code, message = await boxes.refused("UpdateService", cluster="app-c", service="app-svc")
    assert (code, message) == ("ServiceNotFoundException", NOT_FOUND)


async def test_a_service_scaled_to_zero_is_deleted_without_force(
    boxes: Ecs, driver: FakeDriver
) -> None:
    await _setup(boxes, desired=1)
    scaled = await boxes.ok("UpdateService", cluster="app-c", service="app-svc", desiredCount=0)
    assert scaled["service"]["runningCount"] == 0
    assert driver.boxes == {}
    gone = await boxes.ok("DeleteService", cluster="app-c", service="app-svc")
    assert gone["service"]["status"] == "INACTIVE"


async def test_list_services_pages_and_refuses_the_launch_types_not_served(boxes: Ecs) -> None:
    await _setup(boxes, desired=0)
    await boxes.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-two",
        taskDefinition="app-web",
        desiredCount=0,
    )
    first = await boxes.ok("ListServices", cluster="app-c", maxResults=1)
    assert [arn.rsplit("/", 1)[-1] for arn in first["serviceArns"]] == ["app-svc"]
    second = await boxes.ok(
        "ListServices", cluster="app-c", maxResults=1, nextToken=first["nextToken"]
    )
    assert [arn.rsplit("/", 1)[-1] for arn in second["serviceArns"]] == ["app-two"]
    code, message = await boxes.refused("ListServices", cluster="app-c", launchType="FARGATE")
    assert code == "UnsupportedFeatureException"
    assert message == "Only the EC2 launch type is served on this machine."
    code, message = await boxes.refused(
        "ListServices", cluster="app-c", schedulingStrategy="DAEMON"
    )
    assert code == "UnsupportedFeatureException"
    assert (
        message
        == "Only the REPLICA strategy of customer-managed services is served on this machine."
    )
    code, _ = await boxes.refused("ListServices", cluster="app-c", resourceManagementType="MANAGED")
    assert code == "UnsupportedFeatureException"

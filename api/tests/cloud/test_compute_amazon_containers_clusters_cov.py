"""ECS clusters through the server (amazon_containers_clusters.py): the names a call may use, the
tags of a new cluster, the refusals of settings this machine does not serve, and the delete of a
cluster that still has services or tasks.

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
    "containerDefinitions": [{"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256}],
    "cpu": "256",
    "memory": "256",
}
NAME_RULE = "A cluster name is letters, digits, dashes and underscores."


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


async def test_a_cluster_name_is_a_name_or_a_cluster_arn_of_this_machine(boxes: Ecs) -> None:
    code, message = await boxes.refused("CreateCluster", clusterName="bad name")
    assert code == "InvalidParameterException"
    assert message == NAME_RULE
    service_arn = "arn:aws:ecs:us-east-1:000000000000:service/app-c"
    code, message = await boxes.refused("CreateCluster", clusterName=service_arn)
    assert (code, message) == ("InvalidParameterException", NAME_RULE)
    code, message = await boxes.refused("CreateCluster", clusterName="a" * 256)
    assert code == "InvalidParameterException"
    assert message == "clusterName is not text of the allowed length."


async def test_a_new_cluster_gets_the_tags_it_is_sent(boxes: Ecs) -> None:
    made = await boxes.ok(
        "CreateCluster", clusterName="app-t", tags=[{"key": "env", "value": "test"}]
    )
    assert made["cluster"]["tags"] == [{"key": "env", "value": "test"}]
    code, message = await boxes.refused(
        "CreateCluster",
        clusterName="app-u",
        tags=[{"key": "k", "value": "v"}] * 51,
    )
    assert code == "InvalidParameterException"
    assert message == "A list of tags holds 50 tags at most."
    code, message = await boxes.refused(
        "CreateCluster", clusterName="app-v", tags=[{"value": "no key"}]
    )
    assert code == "InvalidParameterException"
    assert message == "A tag needs a key of 1 to 128 characters."
    code, message = await boxes.refused(
        "CreateCluster", clusterName="app-w", tags=[{"key": "k", "value": "v" * 257}]
    )
    assert code == "InvalidParameterException"
    assert message == "A tag value is text of 256 characters at most."


async def test_creating_an_active_cluster_again_gives_the_same_cluster(boxes: Ecs) -> None:
    first = await boxes.ok("CreateCluster", clusterName="app-c")
    again = await boxes.ok("CreateCluster", clusterName="app-c")
    assert again["cluster"]["clusterArn"] == first["cluster"]["clusterArn"]
    assert again["cluster"]["status"] == "ACTIVE"


async def test_settings_this_machine_does_not_serve_are_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused(
        "CreateCluster",
        clusterName="app-c",
        settings=[{"name": "containerInsights", "value": "enabled"}],
    )
    assert code == "UnsupportedFeatureException"
    assert message.startswith("settings is not served on this machine: ")


async def test_describe_needs_between_one_and_a_hundred_clusters(boxes: Ecs) -> None:
    code, message = await boxes.refused("DescribeClusters", clusters=[])
    assert code == "InvalidParameterException"
    assert message == "Describe up to 100 clusters at a time."
    code, message = await boxes.refused(
        "DescribeClusters", clusters=["app-c"], include=["ATTACHMENTS"]
    )
    assert code == "UnsupportedFeatureException"
    assert message == "That include value is not served on this machine: only TAGS is."


async def test_a_cluster_with_services_cannot_be_deleted(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=0,
    )
    code, message = await boxes.refused("DeleteCluster", cluster="app-c")
    assert code == "ClusterContainsServicesException"
    assert message == "The cluster still has services: delete them first."


async def test_a_cluster_with_running_tasks_cannot_be_deleted(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-t")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    ran = await boxes.ok("RunTask", cluster="app-t", taskDefinition="app-web")
    assert ran["failures"] == []
    code, message = await boxes.refused("DeleteCluster", cluster="app-t")
    assert code == "ClusterContainsTasksException"
    assert message == "The cluster still has running tasks: stop them first."
    done: dict[str, Any] = await boxes.ok(
        "StopTask", cluster="app-t", task=ran["tasks"][0]["taskArn"]
    )
    assert done["task"]["lastStatus"] == "STOPPED"
    gone = await boxes.ok("DeleteCluster", cluster="app-t")
    assert gone["cluster"]["status"] == "INACTIVE"

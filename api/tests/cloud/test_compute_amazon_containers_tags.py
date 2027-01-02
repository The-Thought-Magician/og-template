"""ECS tags over the server: a cluster, a task definition, a task and a service keep their tags, and
the ARNs that are not this machine's, or are not there, are not found. The containers are the
in-memory fake; no Docker runs here."""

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
CLUSTER = "arn:aws:ecs:us-east-1:000000000000:cluster/app-c"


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


async def tag(ecs: Ecs, arn: str, tags: list[dict[str, str]]) -> tuple[int, dict[str, Any]]:
    return await ecs.call("TagResource", resourceArn=arn, tags=tags)


async def test_a_cluster_keeps_its_tags_until_they_are_removed(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    assert (await tag(boxes, CLUSTER, [{"key": "team", "value": "ops"}]))[0] == 200
    await tag(boxes, CLUSTER, [{"key": "team", "value": "dev"}, {"key": "env", "value": "test"}])
    listed = await boxes.ok("ListTagsForResource", resourceArn=CLUSTER)
    assert {t["key"]: t["value"] for t in listed["tags"]} == {"team": "dev", "env": "test"}
    await boxes.ok("UntagResource", resourceArn=CLUSTER, tagKeys=["env"])
    listed = await boxes.ok("ListTagsForResource", resourceArn=CLUSTER)
    assert listed["tags"] == [{"key": "team", "value": "dev"}]


async def test_a_task_definition_keeps_its_tags(boxes: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    arn = "arn:aws:ecs:us-east-1:000000000000:task-definition/app-web:1"
    await boxes.ok("TagResource", resourceArn=arn, tags=[{"key": "v", "value": "1"}])
    listed = await boxes.ok("ListTagsForResource", resourceArn=arn)
    assert listed["tags"] == [{"key": "v", "value": "1"}]
    unknown = await boxes.call("ListTagsForResource", resourceArn=arn[:-1] + "9")
    assert unknown[0] == 400


async def test_a_running_task_keeps_its_tags(boxes: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok("CreateCluster", clusterName="app-c")
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    task_arn = ran["tasks"][0]["taskArn"]
    await boxes.ok("TagResource", resourceArn=task_arn, tags=[{"key": "job", "value": "one"}])
    listed = await boxes.ok("ListTagsForResource", resourceArn=task_arn)
    assert listed["tags"] == [{"key": "job", "value": "one"}]


async def test_a_resource_that_is_not_here_is_not_found(boxes: Ecs) -> None:
    for arn in (
        "arn:aws:ecs:us-east-1:000000000000:cluster/missing",
        "arn:aws:ecs:us-east-1:000000000000:container-instance/x",
        "arn:aws:ecs:us-east-1:000000000000:service/app-c/missing",
        "arn:aws:ecs:us-east-1:000000000000:task/app-c/none",
        "arn:aws:ecs:us-east-1:000000000000:task-definition/app-web:x",
        "plain-name",
    ):
        code, _ = await boxes.refused("ListTagsForResource", resourceArn=arn)
        assert code in ("ResourceNotFoundException", "InvalidParameterException"), arn


async def test_a_foreign_arn_is_refused_as_not_this_machines(boxes: Ecs) -> None:
    code, message = await boxes.refused(
        "ListTagsForResource", resourceArn="arn:aws:ecs:eu-west-1:111111111111:cluster/x"
    )
    assert code == "InvalidParameterException"
    assert "not one of this machine's ARNs" in message


async def test_a_resource_needs_its_arn_and_a_tag_list_needs_keys(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    code, _ = await boxes.refused("ListTagsForResource")
    assert code == "InvalidParameterException"
    code, _ = await boxes.refused("UntagResource", resourceArn=CLUSTER, tagKeys=[])
    assert code == "InvalidParameterException"
    code, _ = await boxes.refused("UntagResource", resourceArn=CLUSTER, tagKeys=[1])
    assert code == "InvalidParameterException"


async def test_a_resource_takes_at_most_fifty_tags(boxes: Ecs) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    full = [{"key": f"k{i}", "value": "v"} for i in range(50)]
    await boxes.ok("TagResource", resourceArn=CLUSTER, tags=full)
    code, message = await boxes.refused(
        "TagResource", resourceArn=CLUSTER, tags=[{"key": "extra", "value": "v"}]
    )
    assert code == "LimitExceededException"
    assert "50 tags at most" in message


async def test_a_service_keeps_its_tags(boxes: Ecs, driver: FakeDriver) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=0,
    )
    arn = "arn:aws:ecs:us-east-1:000000000000:service/app-c/app-svc"
    await boxes.ok("TagResource", resourceArn=arn, tags=[{"key": "tier", "value": "web"}])
    listed = await boxes.ok("ListTagsForResource", resourceArn=arn)
    assert listed["tags"] == [{"key": "tier", "value": "web"}]


async def test_an_ecs_body_is_an_object_or_empty(boxes: Ecs) -> None:
    headers = {
        "content-type": "application/x-amz-json-1.1",
        "x-amz-target": "AmazonEC2ContainerServiceV20141113.ListClusters",
    }
    empty = await boxes.aws.send("POST", "/", b"", headers, "ecs")
    assert empty.status_code == 200
    listed = await boxes.aws.send("POST", "/", b"[1]", headers, "ecs")
    assert listed.status_code == 400
    assert listed.json()["__type"] == "SerializationException"
    broken = await boxes.aws.send("POST", "/", b"{broken", headers, "ecs")
    assert broken.status_code == 400

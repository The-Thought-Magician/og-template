"""ECS task definitions through the server (amazon_containers_defs.py): the reference a call may
name, the tags shown on request, the list order and status, and the delete of revisions.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import cast

import pytest

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import Ecs, FakeDriver, add_boxes_key, add_plain_key
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [
        {"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256},
    ],
    "cpu": "256",
    "memory": "256",
}
MISSING = "The specified task definition does not exist."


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


async def test_tags_of_a_definition_are_shown_only_when_asked(boxes: Ecs) -> None:
    tagged = WEB | {"tags": [{"key": "team", "value": "web"}]}
    made = await boxes.ok("RegisterTaskDefinition", **tagged)
    arn = made["taskDefinition"]["taskDefinitionArn"]
    plain_answer = await boxes.ok("DescribeTaskDefinition", taskDefinition=arn)
    assert plain_answer["tags"] == []
    with_tags = await boxes.ok(
        "DescribeTaskDefinition", taskDefinition="app-web:1", include=["TAGS"]
    )
    assert with_tags["tags"] == [{"key": "team", "value": "web"}]


async def test_a_reference_is_a_family_a_revision_or_this_machines_arn(boxes: Ecs) -> None:
    made = await boxes.ok("RegisterTaskDefinition", **WEB)
    arn = made["taskDefinition"]["taskDefinitionArn"]
    by_arn = await boxes.ok("DescribeTaskDefinition", taskDefinition=arn)
    assert by_arn["taskDefinition"]["revision"] == 1
    cluster = await boxes.ok("CreateCluster", clusterName="app-c")
    cluster_arn = cluster["cluster"]["clusterArn"]
    code, message = await boxes.refused("DescribeTaskDefinition", taskDefinition=cluster_arn)
    assert (code, message) == ("ClientException", MISSING)
    code, message = await boxes.refused("DescribeTaskDefinition", taskDefinition="app-web:x")
    assert (code, message) == ("ClientException", MISSING)
    code, message = await boxes.refused("DescribeTaskDefinition", taskDefinition="not a name!")
    assert (code, message) == ("ClientException", MISSING)


async def test_without_a_revision_the_newest_active_one_is_described(boxes: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok("RegisterTaskDefinition", **WEB)
    newest = await boxes.ok("DescribeTaskDefinition", taskDefinition="app-web")
    assert newest["taskDefinition"]["revision"] == 2
    await boxes.ok("DeregisterTaskDefinition", taskDefinition="app-web:2")
    older = await boxes.ok("DescribeTaskDefinition", taskDefinition="app-web")
    assert older["taskDefinition"]["revision"] == 1
    code, message = await boxes.refused("RegisterTaskDefinition", **(WEB | {"family": "other-web"}))
    assert code == "AccessDeniedException"
    assert message == "This key may not use that family name."


async def test_a_key_without_a_prefix_sees_no_definition(boxes: Ecs, plain: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    code, message = await plain.refused("DescribeTaskDefinition", taskDefinition="app-web")
    assert (code, message) == ("ClientException", MISSING)


async def test_lists_filter_by_status_and_sort_newest_first(boxes: Ecs) -> None:
    for _ in range(3):
        await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok("DeregisterTaskDefinition", taskDefinition="app-web:1")
    inactive = await boxes.ok("ListTaskDefinitions", status="INACTIVE")
    assert [arn.rsplit("/", 1)[-1] for arn in inactive["taskDefinitionArns"]] == ["app-web:1"]
    active = await boxes.ok("ListTaskDefinitions", familyPrefix="app-")
    assert [arn.rsplit("/", 1)[-1] for arn in active["taskDefinitionArns"]] == [
        "app-web:2",
        "app-web:3",
    ]
    newest = await boxes.ok("ListTaskDefinitions", familyPrefix="app-", sort="DESC")
    assert [arn.rsplit("/", 1)[-1] for arn in newest["taskDefinitionArns"]] == [
        "app-web:3",
        "app-web:2",
    ]
    families = await boxes.ok("ListTaskDefinitionFamilies", status="INACTIVE")
    assert families["families"] == ["app-web"]
    code, message = await boxes.refused("ListTaskDefinitions", status="DRAFT")
    assert code == "InvalidParameterException"
    assert message == "status must be ACTIVE or INACTIVE."


async def test_delete_removes_inactive_revisions_and_names_the_rest(boxes: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok("RegisterTaskDefinition", **WEB)
    await boxes.ok("DeregisterTaskDefinition", taskDefinition="app-web:1")
    out = await boxes.ok(
        "DeleteTaskDefinitions", taskDefinitions=["app-web:1", "app-web:2", "app-web:9", 5]
    )
    assert [d["taskDefinitionArn"].rsplit("/", 1)[-1] for d in out["taskDefinitions"]] == [
        "app-web:1"
    ]
    assert out["taskDefinitions"][0]["status"] == "DELETE_IN_PROGRESS"
    reasons = {failure["arn"].rsplit("/", 1)[-1]: failure["reason"] for failure in out["failures"]}
    assert reasons == {
        "app-web:2": "The task definition is ACTIVE: deregister it first.",
        "app-web:9": "MISSING",
        "5": "MISSING",
    }
    code, message = await boxes.refused("DescribeTaskDefinition", taskDefinition="app-web:1")
    assert (code, message) == ("ClientException", MISSING)


async def test_delete_needs_between_one_and_a_hundred_references(boxes: Ecs) -> None:
    await boxes.ok("RegisterTaskDefinition", **WEB)
    code, message = await boxes.refused("DeleteTaskDefinitions", taskDefinitions=[])
    assert code == "InvalidParameterException"
    assert message == "Delete up to 100 task definitions at a time."
    code, _ = await boxes.refused("DeleteTaskDefinitions", taskDefinitions="app-web:1")
    assert code == "InvalidParameterException"
    too_many = [f"app-web:{n}" for n in range(101)]
    code, _ = await boxes.refused("DeleteTaskDefinitions", taskDefinitions=too_many)
    assert code == "InvalidParameterException"

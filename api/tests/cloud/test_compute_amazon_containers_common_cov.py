"""The shared helpers of the container calls (amazon_containers_common.py), checked through the
server: the text, number and flag limits, the page token, and the one driver of the process.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import cast

import pytest

from app.cloud.compute.amazon_containers_common import close_driver, current_driver, use_driver
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import Ecs, FakeDriver, add_boxes_key
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [{"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256}],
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


async def test_the_process_makes_one_driver_on_first_use_and_closes_it(driver: FakeDriver) -> None:
    use_driver(None)
    first = current_driver()
    assert isinstance(first, ContainerDriver)
    assert current_driver() is first
    await close_driver()
    second = current_driver()
    assert second is not first
    await close_driver()
    use_driver(cast(ContainerDriver, driver))


async def test_closing_with_no_driver_does_nothing(driver: FakeDriver) -> None:
    use_driver(None)
    await close_driver()
    use_driver(cast(ContainerDriver, driver))


async def test_a_required_text_that_is_missing_is_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused("DescribeTaskDefinition")
    assert code == "InvalidParameterException"
    assert message == "taskDefinition is required."


async def test_a_text_of_the_wrong_length_or_with_a_nul_is_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused("CreateCluster", clusterName="bad\x00name")
    assert code == "InvalidParameterException"
    assert message == "clusterName is not text of the allowed length."
    code, message = await boxes.refused("CreateCluster", clusterName=7)
    assert code == "InvalidParameterException"
    assert message == "clusterName is not text of the allowed length."


async def test_a_count_outside_its_range_and_a_flag_that_is_not_a_flag_are_refused(
    boxes: Ecs,
) -> None:
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    code, message = await boxes.refused(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        desiredCount=101,
    )
    assert code == "InvalidParameterException"
    assert message == "desiredCount must be a whole number from 0 to 100."
    code, message = await boxes.refused(
        "CreateService",
        cluster="app-c",
        serviceName="app-svc",
        taskDefinition="app-web",
        enableExecuteCommand="yes",
    )
    assert code == "InvalidParameterException"
    assert message == "enableExecuteCommand must be true or false."


async def test_a_page_token_this_machine_did_not_give_is_refused(boxes: Ecs) -> None:
    code, message = await boxes.refused("ListClusters", nextToken="not-a-token")
    assert code == "InvalidParameterException"
    assert message == "nextToken is not one this machine gave."


async def test_a_page_of_the_list_comes_back_with_the_next_token(boxes: Ecs) -> None:
    for name in ("app-a", "app-b", "app-c"):
        await boxes.ok("CreateCluster", clusterName=name)
    first = await boxes.ok("ListClusters", maxResults=2)
    assert [arn.rsplit("/", 1)[-1] for arn in first["clusterArns"]] == ["app-a", "app-b"]
    second = await boxes.ok("ListClusters", maxResults=2, nextToken=first["nextToken"])
    assert [arn.rsplit("/", 1)[-1] for arn in second["clusterArns"]] == ["app-c"]
    assert second["nextToken"] is None

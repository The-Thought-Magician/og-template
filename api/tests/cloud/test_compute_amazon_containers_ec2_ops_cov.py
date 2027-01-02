"""EC2 machines through the server (amazon_containers_ec2_ops.py and the version check of
amazon_containers_ec2.py): the refusals of each call, the states a machine moves through, and what
happens when the container under a machine is gone or fails.

No Docker and no network: the driver is the in-memory fake of amazon_containers_support.py. A test
that makes the driver fail swaps one of its calls for a failing one, for that test only.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.amazon_containers_ec2_sizes import vm_settings
from app.cloud.compute.tables_amazon_containers import Ec2Instance
from app.cloud.containers import ContainerDriver, ContainerError

from .amazon_containers_support import (
    Ec2,
    FakeDriver,
    add_boxes_key,
    add_other_key,
    add_plain_key,
)
from .conftest import Aws

AMI = "ami-0123456789abcdef0"
MISSING_ID = "i-" + "0" * 17


@pytest.fixture
def driver() -> Iterator[FakeDriver]:
    fake = FakeDriver()
    use_driver(cast(ContainerDriver, fake))
    yield fake
    use_driver(None)


@pytest.fixture
def images(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("COMPUTE_VM_IMAGES", json.dumps({AMI: "alpine:3.20"}))
    vm_settings.cache_clear()
    yield
    vm_settings.cache_clear()


@pytest.fixture
async def boxes(cloud: object, aws: Aws, driver: FakeDriver, images: None) -> AsyncIterator[Ec2]:
    await add_boxes_key(cloud)
    yield Ec2(Aws(aws.http, "test-boxes", "test-boxes-secret"))


@pytest.fixture
async def other(cloud: object, aws: Aws, images: None) -> Ec2:
    await add_other_key(cloud)
    return Ec2(Aws(aws.http, "test-other", "test-other-secret"))


@pytest.fixture
async def plain(cloud: object, aws: Aws, images: None) -> Ec2:
    await add_plain_key(cloud)
    return Ec2(Aws(aws.http, "test-plain", "test-plain-secret"))


async def _run(ec2: Ec2) -> str:
    root = await ec2.ok(
        "RunInstances", ImageId=AMI, InstanceType="t3.micro", MinCount=1, MaxCount=1
    )
    return root.findtext("instancesSet/item/instanceId", "")


async def _state_of(ec2: Ec2, instance: str) -> str:
    root = await ec2.ok("DescribeInstances", **{"InstanceId.1": instance})
    return root.findtext("reservationSet/item/instancesSet/item/instanceState/name", "")


async def test_a_wrong_api_version_is_refused_by_the_ec2_door(boxes: Ec2) -> None:
    status, root = await boxes.call("DescribeInstances", Version="2010-01-01")
    assert status == 400
    assert root.findtext("Errors/Error/Code") == "InvalidParameterValue"


async def test_a_machine_needs_an_image_a_size_and_one_count(boxes: Ec2) -> None:
    code, message = await boxes.refused("RunInstances", ImageId=AMI, InstanceType="t3.micro")
    assert code == "UnsupportedOperation"
    assert message == "This machine starts one machine per call: send MinCount=1 and MaxCount=1."
    code, _ = await boxes.refused(
        "RunInstances", ImageId=AMI, InstanceType="t3.micro", MinCount=2, MaxCount=2
    )
    assert code == "UnsupportedOperation"


async def test_tags_on_a_machine_are_checked_and_only_instance_tags_are_served(boxes: Ec2) -> None:
    code, message = await boxes.refused(
        "RunInstances",
        ImageId=AMI,
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        **{"TagSpecification.1.ResourceType": "volume"},
    )
    assert code == "UnsupportedOperation"
    assert message == "Only tags on the instance are served on this machine."
    code, message = await boxes.refused(
        "RunInstances",
        ImageId=AMI,
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        **{
            "TagSpecification.1.ResourceType": "instance",
            "TagSpecification.1.Tag.1.Key": "k" * 129,
        },
    )
    assert code == "InvalidParameterValue"
    assert message == "A tag key is 1 to 128 characters and a value 256 at most."


async def test_a_tag_needs_a_key_and_a_machine_holds_fifty_tags(boxes: Ec2) -> None:
    instance = await _run(boxes)
    code, message = await boxes.refused(
        "CreateTags", **{"ResourceId.1": instance, "Tag.1.Value": "no key"}
    )
    assert code == "InvalidParameterValue"
    assert message == "A tag key is 1 to 128 characters and a value 256 at most."
    code, message = await boxes.refused("CreateTags", **{"ResourceId.1": instance})
    assert code == "MissingParameter"
    assert message == "At least one tag is required."
    fifty = {f"Tag.{n}.Key": f"k{n}" for n in range(1, 51)}
    await boxes.ok("CreateTags", **{"ResourceId.1": instance} | fifty)
    code, message = await boxes.refused(
        "CreateTags", **{"ResourceId.1": instance, "Tag.1.Key": "one-more"}
    )
    assert code == "TagLimitExceeded"
    assert message == "A machine holds 50 tags at most."


async def test_a_call_needs_an_instance_id_in_the_form_ec2_uses(boxes: Ec2) -> None:
    code, message = await boxes.refused("StopInstances")
    assert code == "MissingParameter"
    assert message == "At least one instance ID is required."
    code, message = await boxes.refused("StopInstances", **{"InstanceId.1": "x-1"})
    assert code == "InvalidInstanceID.Malformed"
    assert message == "That instance ID is not in the form EC2 uses."


async def test_another_keys_machine_is_not_found(boxes: Ec2, other: Ec2) -> None:
    instance = await _run(boxes)
    code, message = await other.refused("StopInstances", **{"InstanceId.1": instance})
    assert code == "InvalidInstanceID.NotFound"
    assert message == "The instance ID does not exist."
    code, _ = await boxes.refused("StopInstances", **{"InstanceId.1": MISSING_ID})
    assert code == "InvalidInstanceID.NotFound"


async def test_describe_pages_and_unknown_ids_and_filters_are_refused(boxes: Ec2) -> None:
    await _run(boxes)
    code, message = await boxes.refused("DescribeInstances", MaxResults=5)
    assert code == "UnsupportedOperation"
    assert message == "Pages are not served on this machine: the list comes back whole."
    code, _ = await boxes.refused("DescribeInstances", **{"InstanceId.1": MISSING_ID})
    assert code == "InvalidInstanceID.NotFound"
    code, message = await boxes.refused("DescribeInstances", **{"Filter.1.Name": "vpc-id"})
    assert code == "UnsupportedOperation"
    assert message == "That filter is not served on this machine."
    code, _ = await boxes.refused("DescribeInstances", **{"Filter.1": "vpc-id"})
    assert code == "InvalidParameterValue"
    code, _ = await boxes.refused("DescribeInstances", **{"InstanceId.1.Foo": "x"})
    assert code == "InvalidParameterValue"


async def test_a_filter_by_instance_id_keeps_only_that_machine(boxes: Ec2) -> None:
    first = await _run(boxes)
    await _run(boxes)
    root = await boxes.ok(
        "DescribeInstances", **{"Filter.1.Name": "instance-id", "Filter.1.Value.1": first}
    )
    ids = [item.findtext("instanceId") for item in root.iter("item") if item.findtext("instanceId")]
    assert ids == [first]


async def test_a_stop_and_a_start_that_change_nothing_report_the_same_state(boxes: Ec2) -> None:
    instance = await _run(boxes)
    root = await boxes.ok("StopInstances", **{"InstanceId.1": instance})
    assert root.findtext("instancesSet/item/currentState/name") == "stopped"
    again = await boxes.ok("StopInstances", **{"InstanceId.1": instance})
    assert again.findtext("instancesSet/item/previousState/name") == "stopped"
    assert again.findtext("instancesSet/item/currentState/name") == "stopped"
    started = await boxes.ok("StartInstances", **{"InstanceId.1": instance})
    assert started.findtext("instancesSet/item/currentState/name") == "running"
    running = await boxes.ok("StartInstances", **{"InstanceId.1": instance})
    assert running.findtext("instancesSet/item/previousState/name") == "running"


async def test_hibernate_and_additional_info_are_refused(boxes: Ec2) -> None:
    instance = await _run(boxes)
    code, message = await boxes.refused(
        "StopInstances", **{"InstanceId.1": instance, "Hibernate": "true"}
    )
    assert code == "UnsupportedOperation"
    assert message == "Hibernate is not served on this machine."
    code, message = await boxes.refused(
        "StartInstances", **{"InstanceId.1": instance, "AdditionalInfo": "x"}
    )
    assert code == "UnsupportedOperation"
    assert message == "AdditionalInfo is not served on this machine."


async def test_a_terminated_machine_cannot_be_stopped_or_started(boxes: Ec2) -> None:
    instance = await _run(boxes)
    await boxes.ok("TerminateInstances", **{"InstanceId.1": instance})
    code, message = await boxes.refused("StopInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"
    assert message == "The instance is terminated, so it cannot be stopped."
    code, message = await boxes.refused("StartInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"
    assert message == "The instance is terminated, so it cannot be started."


async def test_a_reboot_needs_a_running_machine(boxes: Ec2) -> None:
    instance = await _run(boxes)
    await boxes.ok("StopInstances", **{"InstanceId.1": instance})
    code, message = await boxes.refused("RebootInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"
    assert message == "The instance is not running, so it cannot be rebooted."
    await boxes.ok("StartInstances", **{"InstanceId.1": instance})
    await boxes.ok("RebootInstances", **{"InstanceId.1": instance})
    assert await _state_of(boxes, instance) == "running"


async def test_a_machine_whose_container_is_gone_shows_as_terminated(
    boxes: Ec2, driver: FakeDriver
) -> None:
    instance = await _run(boxes)
    driver.boxes.clear()
    assert await _state_of(boxes, instance) == "terminated"


async def test_a_stop_of_a_machine_whose_container_is_gone_is_refused(
    boxes: Ec2, driver: FakeDriver
) -> None:
    instance = await _run(boxes)
    driver.boxes.clear()
    code, message = await boxes.refused("StopInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"
    assert message == "The machine's container is gone, so it cannot be stopped."


async def test_a_start_that_fails_says_why_and_keeps_the_machine_stopped(
    boxes: Ec2, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = await _run(boxes)
    await boxes.ok("StopInstances", **{"InstanceId.1": instance})
    driver.boxes.clear()
    code, message = await boxes.refused("StartInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"
    assert message == "The machine's container is gone: terminate it and run another."

    instance = await _run(boxes)
    await boxes.ok("StopInstances", **{"InstanceId.1": instance})

    async def refuse_start(ref: str) -> None:
        raise ContainerError("The driver would not start it.")

    monkeypatch.setattr(driver, "start", refuse_start)
    code, message = await boxes.refused("StartInstances", **{"InstanceId.1": instance})
    assert code == "UnsupportedOperation"
    assert message == "The driver would not start it."


async def test_a_reboot_that_fails_in_the_driver_says_why(
    boxes: Ec2, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = await _run(boxes)

    async def refuse_stop(ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The driver would not stop it.")

    monkeypatch.setattr(driver, "stop", refuse_stop)
    code, message = await boxes.refused("RebootInstances", **{"InstanceId.1": instance})
    assert code == "UnsupportedOperation"
    assert message == "The driver would not stop it."


async def test_a_stop_that_fails_while_the_container_is_there_is_not_hidden(
    boxes: Ec2, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = await _run(boxes)

    async def refuse_stop(ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The driver would not stop it.")

    monkeypatch.setattr(driver, "stop", refuse_stop)
    status, root = await boxes.call("StopInstances", **{"InstanceId.1": instance})
    assert status == 500
    assert root.findtext("Errors/Error/Code") == "InternalError"
    assert await _state_of(boxes, instance) == "running"


async def test_terminate_takes_a_machine_whose_container_is_already_gone(
    boxes: Ec2, driver: FakeDriver
) -> None:
    instance = await _run(boxes)
    driver.boxes.clear()
    root = await boxes.ok("TerminateInstances", **{"InstanceId.1": instance})
    assert root.findtext("instancesSet/item/currentState/name") == "terminated"
    again = await boxes.ok("TerminateInstances", **{"InstanceId.1": instance})
    assert again.findtext("instancesSet/item/previousState/name") == "terminated"


async def test_terminate_fails_while_the_container_is_still_there(
    boxes: Ec2, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = await _run(boxes)

    async def refuse_remove(ref: str) -> None:
        raise ContainerError("The driver would not remove it.")

    monkeypatch.setattr(driver, "remove", refuse_remove)
    status, root = await boxes.call("TerminateInstances", **{"InstanceId.1": instance})
    assert status == 500
    assert root.findtext("Errors/Error/Code") == "InternalError"
    assert await _state_of(boxes, instance) == "running"


async def test_a_machine_that_cannot_be_saved_is_removed_from_the_driver(
    boxes: Ec2, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_flush = AsyncSession.flush

    async def failing_flush(self: AsyncSession, objects: Any = None) -> None:
        if any(isinstance(item, Ec2Instance) for item in self.new):
            raise OSError("the database is full")
        await real_flush(self, objects)

    monkeypatch.setattr(AsyncSession, "flush", failing_flush)
    status, root = await boxes.call(
        "RunInstances", ImageId=AMI, InstanceType="t3.micro", MinCount=1, MaxCount=1
    )
    assert status == 500
    assert root.findtext("Errors/Error/Code") == "InternalError"
    assert driver.boxes == {}


async def test_describe_tags_filters_by_machine_and_by_key(boxes: Ec2) -> None:
    first = await _run(boxes)
    second = await _run(boxes)
    await boxes.ok("CreateTags", **{"ResourceId.1": first, "Tag.1.Key": "env", "Tag.1.Value": "a"})
    await boxes.ok("CreateTags", **{"ResourceId.1": second, "Tag.1.Key": "env", "Tag.1.Value": "b"})
    only_first = await boxes.ok(
        "DescribeTags", **{"Filter.1.Name": "resource-id", "Filter.1.Value.1": first}
    )
    values = [item.findtext("value") for item in only_first.iter("item") if item.findtext("key")]
    assert values == ["a"]
    typed = await boxes.ok(
        "DescribeTags",
        **{
            "Filter.1.Name": "resource-type",
            "Filter.1.Value.1": "instance",
            "Filter.2.Name": "key",
            "Filter.2.Value.1": "env",
        },
    )
    assert len([item for item in typed.iter("item") if item.findtext("key")]) == 2
    code, message = await boxes.refused(
        "DescribeTags", **{"Filter.1.Name": "resource-type", "Filter.1.Value.1": "volume"}
    )
    assert code == "UnsupportedOperation"
    assert message == "Only tags on instances are served on this machine."
    code, message = await boxes.refused("DescribeTags", **{"Filter.1.Name": "tag:x"})
    assert code == "UnsupportedOperation"
    assert message == "That filter is not served on this machine."
    code, _ = await boxes.refused("DescribeTags", MaxResults=3)
    assert code == "UnsupportedOperation"


async def test_delete_tags_needs_a_key_and_removes_the_named_tags(boxes: Ec2) -> None:
    instance = await _run(boxes)
    await boxes.ok(
        "CreateTags",
        **{
            "ResourceId.1": instance,
            "Tag.1.Key": "a",
            "Tag.1.Value": "1",
            "Tag.2.Key": "b",
            "Tag.2.Value": "2",
        },
    )
    code, message = await boxes.refused(
        "DeleteTags", **{"ResourceId.1": instance, "Tag.1.Value": "1"}
    )
    assert code == "MissingParameter"
    assert message == "A tag to delete needs a Key."
    await boxes.ok("DeleteTags", **{"ResourceId.1": instance, "Tag.1.Key": "a", "Tag.1.Value": "1"})
    left = await boxes.ok("DescribeTags")
    assert [item.findtext("key") for item in left.iter("item") if item.findtext("key")] == ["b"]


async def test_a_plain_key_may_not_run_or_stop_machines(plain: Ec2) -> None:
    code, _ = await plain.refused(
        "RunInstances", ImageId=AMI, InstanceType="t3.micro", MinCount=1, MaxCount=1
    )
    assert code == "UnauthorizedOperation"
    code, _ = await plain.refused("StopInstances", **{"InstanceId.1": MISSING_ID})
    assert code == "UnauthorizedOperation"


async def test_a_signed_ec2_form_sent_to_another_path_is_not_answered_as_ec2(boxes: Ec2) -> None:
    response = await boxes.aws.send(
        "POST",
        "/elsewhere",
        b"Action=DescribeInstances&Version=2016-11-15",
        {"content-type": "application/x-www-form-urlencoded"},
        "ec2",
    )
    assert response.status_code >= 400
    assert b"DescribeInstancesResponse" not in response.content

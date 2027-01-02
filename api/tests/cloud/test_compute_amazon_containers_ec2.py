"""Amazon EC2 virtual machines on this machine, over the server's own routes, with a fake driver.

A machine is a container with the size's memory and CPU. No Docker and no network are used.
"""

import json
from collections.abc import AsyncIterator, Iterator
from typing import cast
from xml.etree import ElementTree

import pytest

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.amazon_containers_ec2_sizes import vm_settings
from app.cloud.containers import ContainerDriver

from .amazon_containers_support import (
    OFF,
    Ec2,
    FakeDriver,
    add_boxes_key,
    add_other_key,
    add_plain_key,
    settings,
)
from .conftest import Aws

AMI = "ami-0123456789abcdef0"


@pytest.fixture
def driver() -> Iterator[FakeDriver]:
    fake = FakeDriver()
    use_driver(cast(ContainerDriver, fake))
    yield fake
    use_driver(None)


@pytest.fixture
def images(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """One AMI mapped to one container image. The settings are read again for each test."""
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


async def _run(ec2: Ec2, **extra: str) -> tuple[str, str]:
    """Runs one machine. Returns (reservation id, instance id)."""
    root = await ec2.ok(
        "RunInstances", ImageId=AMI, InstanceType="t3.micro", MinCount=1, MaxCount=1, **extra
    )
    instance = root.find("instancesSet/item")
    assert instance is not None
    return root.findtext("reservationId", ""), instance.findtext("instanceId", "")


def _state(root: ElementTree.Element, instance: str) -> str:
    for item in root.iter("item"):
        if item.findtext("instanceId") == instance:
            return item.findtext("instanceState/name", "")
    raise AssertionError("instance not in answer")


async def test_machines_are_off_by_default(boxes: Ec2) -> None:
    use_driver(cast(ContainerDriver, FakeDriver(settings=settings(cloud_run_containers=False))))
    code, message = await boxes.refused("RunInstances", ImageId=AMI, MinCount=1, MaxCount=1)
    assert code == "UnsupportedOperation"
    assert message == OFF


async def test_run_describe_and_the_limits_of_the_size(boxes: Ec2, driver: FakeDriver) -> None:
    reservation, instance = await _run(boxes)
    assert instance.startswith("i-") and len(instance) == 19
    assert reservation.startswith("r-")
    box = next(iter(driver.boxes.values()))
    assert box.spec.memory_mb == 1024
    assert box.spec.image == "alpine:3.20"
    assert box.spec.cpus == 1.0
    root = await boxes.ok("DescribeInstances", **{"InstanceId.1": instance})
    assert _state(root, instance) == "running"
    assert root.find("reservationSet/item/reservationId") is not None


async def test_an_unmapped_image_and_an_unknown_size_are_refused(boxes: Ec2) -> None:
    code, _ = await boxes.refused(
        "RunInstances", ImageId="ami-ffffffffffffffff0", MinCount=1, MaxCount=1
    )
    assert code == "InvalidAMIID.NotFound"
    code, message = await boxes.refused(
        "RunInstances", ImageId=AMI, InstanceType="x9.huge", MinCount=1, MaxCount=1
    )
    assert code == "InvalidParameterValue"
    assert "Its types are t3.nano, t3.micro, t3.small, t3.medium." in message


async def test_a_size_above_the_container_limit_is_refused_by_the_driver(boxes: Ec2) -> None:
    code, message = await boxes.refused(
        "RunInstances", ImageId=AMI, InstanceType="t3.medium", MinCount=1, MaxCount=1
    )
    assert code == "UnsupportedOperation"
    assert "The memory in MB" in message


async def test_stop_start_reboot_and_terminate(boxes: Ec2, driver: FakeDriver) -> None:
    _, instance = await _run(boxes)
    stopped = await boxes.ok("StopInstances", **{"InstanceId.1": instance})
    assert stopped.find("instancesSet/item/currentState/name") is not None
    assert (
        _state(await boxes.ok("DescribeInstances", **{"InstanceId.1": instance}), instance)
        == "stopped"
    )
    started = await boxes.ok("StartInstances", **{"InstanceId.1": instance})
    assert started.findtext("instancesSet/item/currentState/name") == "running"
    assert (
        _state(await boxes.ok("DescribeInstances", **{"InstanceId.1": instance}), instance)
        == "running"
    )
    await boxes.ok("RebootInstances", **{"InstanceId.1": instance})
    done = await boxes.ok("TerminateInstances", **{"InstanceId.1": instance})
    assert done.findtext("instancesSet/item/currentState/name") == "terminated"
    assert driver.boxes == {}
    assert (
        _state(await boxes.ok("DescribeInstances", **{"InstanceId.1": instance}), instance)
        == "terminated"
    )
    code, _ = await boxes.refused("StartInstances", **{"InstanceId.1": instance})
    assert code == "IncorrectInstanceState"


async def test_a_machine_that_exited_shows_as_stopped(boxes: Ec2, driver: FakeDriver) -> None:
    _, instance = await _run(boxes)
    driver.exit_all()
    root = await boxes.ok("DescribeInstances", **{"InstanceId.1": instance})
    assert _state(root, instance) == "stopped"
    assert root.find(".//stateReason/message") is not None


async def test_filters_and_a_list_sent_without_numbers(boxes: Ec2) -> None:
    _, first = await _run(boxes)
    _, second = await _run(boxes)
    await boxes.ok("StopInstances", **{"InstanceId.1": second})
    running = await boxes.ok(
        "DescribeInstances",
        **{"Filter.1.Name": "instance-state-name", "Filter.1.Value.1": "running"},
    )
    assert [
        item.findtext("instanceId") for item in running.iter("item") if item.findtext("instanceId")
    ] == [first]
    code, _ = await boxes.refused(
        "DescribeInstances", **{"Filter.1.Name": "vpc-id", "Filter.1.Value.1": "x"}
    )
    assert code == "UnsupportedOperation"
    code, _ = await boxes.refused(
        "DescribeInstances", **{"Filter.1.Name": "instance-id", "Filter.1.Value": "x"}
    )
    assert code == "InvalidParameterValue"
    code, _ = await boxes.refused("DescribeInstances", **{"InstanceId": "i-0123456789abcdef0"})
    assert code == "InvalidParameterValue"


async def test_tags_create_describe_delete(boxes: Ec2) -> None:
    _, instance = await _run(
        boxes,
        **{
            "TagSpecification.1.ResourceType": "instance",
            "TagSpecification.1.Tag.1.Key": "team",
            "TagSpecification.1.Tag.1.Value": "a",
        },
    )
    await boxes.ok(
        "CreateTags", **{"ResourceId.1": instance, "Tag.1.Key": "env", "Tag.1.Value": "test"}
    )
    tags = await boxes.ok(
        "DescribeTags", **{"Filter.1.Name": "resource-id", "Filter.1.Value.1": instance}
    )
    keys = sorted(item.findtext("key", "") for item in tags.iter("item") if item.findtext("key"))
    assert keys == ["env", "team"]
    await boxes.ok("DeleteTags", **{"ResourceId.1": instance, "Tag.1.Key": "team"})
    tags = await boxes.ok("DescribeTags", **{"Filter.1.Name": "key", "Filter.1.Value.1": "team"})
    assert not [item for item in tags.iter("item") if item.findtext("key")]


async def test_a_key_sees_only_its_own_machines(boxes: Ec2, other: Ec2, plain: Ec2) -> None:
    _, instance = await _run(boxes)
    code, _ = await other.refused("DescribeInstances", **{"InstanceId.1": instance})
    assert code == "InvalidInstanceID.NotFound"
    code, _ = await plain.refused("DescribeInstances")
    assert code == "UnauthorizedOperation"


async def test_client_token_gives_the_same_machine(boxes: Ec2, driver: FakeDriver) -> None:
    first = await boxes.ok("RunInstances", ImageId=AMI, MinCount=1, MaxCount=1, ClientToken="t-1")
    again = await boxes.ok("RunInstances", ImageId=AMI, MinCount=1, MaxCount=1, ClientToken="t-1")
    assert first.findtext("instancesSet/item/instanceId") == again.findtext(
        "instancesSet/item/instanceId"
    )
    assert len(driver.boxes) == 1


async def test_fields_this_machine_does_not_serve_are_refused(boxes: Ec2) -> None:
    code, message = await boxes.refused(
        "RunInstances", ImageId=AMI, MinCount=1, MaxCount=1, KeyName="k"
    )
    assert code == "UnsupportedOperation"
    assert message == "KeyName is not served on this machine."
    code, _ = await boxes.refused("RunInstances", ImageId=AMI, MinCount=2, MaxCount=2)
    assert code == "UnsupportedOperation"
    code, _ = await boxes.refused(
        "RunInstances", ImageId=AMI, MinCount=1, MaxCount=1, DryRun="true"
    )
    assert code == "UnsupportedOperation"


async def test_malformed_and_unknown_ids_and_actions(boxes: Ec2) -> None:
    code, _ = await boxes.refused("DescribeInstances", **{"InstanceId.1": "i-1"})
    assert code == "InvalidInstanceID.Malformed"
    code, _ = await boxes.refused("DescribeInstances", **{"InstanceId.1": "i-0123456789abcdef0"})
    assert code == "InvalidInstanceID.NotFound"
    code, message = await boxes.refused("NoSuchAction")
    assert code == "InvalidAction"
    assert message == "This EC2 action does not exist."


async def test_unserved_actions_are_refused_by_name(boxes: Ec2) -> None:
    code, message = await boxes.refused("CreateKeyPair", KeyName="k")
    assert code == "UnsupportedOperation"
    assert message.startswith("CreateKeyPair is not served on this machine: key pairs")
    code, message = await boxes.refused("CreateVolume", AvailabilityZone="a")
    assert code == "UnsupportedOperation"
    assert "volumes" in message

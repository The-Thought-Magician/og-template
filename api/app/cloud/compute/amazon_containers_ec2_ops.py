"""EC2 virtual machines: run, describe, stop, start, reboot, terminate, and the tags of a machine.

A machine is one container of the shared driver, with the memory and CPU of its size. It has no
network of its own, no key pair, no security group and no disk of its own: those are refused by
name. A machine belongs to the key that ran it, and another key sees it as not found.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import Ask, Body
from app.cloud.compute.amazon_containers_ec2_sizes import (
    image_of,
    instance_id,
    is_instance_id,
    reservation_id,
    size_of,
    state_of,
    vm_settings,
)
from app.cloud.compute.amazon_containers_ec2_xml import (
    Node,
    flag,
    number,
    records,
    strings,
    text_of,
)
from app.cloud.compute.tables_amazon_containers import Ec2Instance
from app.cloud.containers import ContainerError, ContainerSpec
from app.cloud.containers.spec import DEFAULT_USER

# The API's integers are 32 bits.
INT_MAX = 2**31 - 1
NOT_FOUND = Refused("InvalidInstanceID.NotFound", "The instance ID does not exist.", 400)
OFF = "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
RUN_KEYS = frozenset(
    {"ImageId", "InstanceType", "MinCount", "MaxCount", "TagSpecification", "ClientToken", "DryRun"}
)
DESCRIBE_KEYS = frozenset({"InstanceId", "Filter", "DryRun", "MaxResults", "NextToken"})
STOP_KEYS = frozenset({"InstanceId", "Hibernate", "SkipOsShutdown", "Force", "DryRun"})
START_KEYS = frozenset({"InstanceId", "AdditionalInfo", "DryRun"})
TAG_KEYS = frozenset({"ResourceId", "Tag", "DryRun"})
DELETE_TAG_KEYS = frozenset({"ResourceId", "Tag", "DryRun"})
DESCRIBE_TAG_KEYS = frozenset({"Filter", "DryRun", "MaxResults", "NextToken"})
FILTERS = frozenset({"instance-id", "instance-state-name"})
TAG_FILTERS = frozenset({"resource-id", "resource-type", "key"})
MAX_TAGS = 50


def _unserved(node: Node, allowed: frozenset[str]) -> None:
    """A field this machine does not serve is refused by name, when it is sent with a value."""
    for key, value in node.items():
        if key not in allowed and value not in ("", "false", {}, []):
            raise Refused("UnsupportedOperation", f"{key} is not served on this machine.", 400)


def _no_dry_run(node: Node) -> None:
    if flag(node, "DryRun"):
        raise Refused("UnsupportedOperation", "Dry runs are not served on this machine.", 400)


def _key_may_run(ask: Ask) -> None:
    """A key without the containers option may not run machines, because it has no names to use."""
    if ask.caller.container_prefix is None:
        raise Refused(
            "UnauthorizedOperation",
            "This key may not run virtual machines: it needs the containers option.",
            403,
        )


def _need_containers(ask: Ask) -> None:
    if not ask.containers_on:
        raise Refused("UnsupportedOperation", OFF, 400)


def _driver_refusal(error: ContainerError) -> Refused:
    """The driver's own plain sentence, in EC2's error shape."""
    return Refused("UnsupportedOperation", error.message, 400)


def _tags(node: Node, name: str) -> list[dict[str, str]]:
    """Tags sent as Key and Value, numbered. A key is 1 to 128 characters, a value is 256 at
    most."""
    out: list[dict[str, str]] = []
    for item in records(node, name):
        key = text_of(item, "Key")
        value = text_of(item, "Value") or ""
        if key is None or not 1 <= len(key) <= 128 or len(value) > 256:
            raise Refused(
                "InvalidParameterValue",
                "A tag key is 1 to 128 characters and a value 256 at most.",
                400,
            )
        out.append({"key": key, "value": value})
    return out


def _merged(current: list[dict[str, str]], new: list[dict[str, str]]) -> list[dict[str, str]]:
    by_key = {tag["key"]: tag["value"] for tag in current}
    by_key.update({tag["key"]: tag["value"] for tag in new})
    if len(by_key) > MAX_TAGS:
        raise Refused("TagLimitExceeded", f"A machine holds {MAX_TAGS} tags at most.", 400)
    return [{"key": key, "value": value} for key, value in by_key.items()]


def instance_body(ask: Ask, row: Ec2Instance) -> Body:
    """An instance as EC2 describes it. Fields this machine does not have, such as addresses, are
    not sent."""
    body: Body = {
        "instanceId": row.id,
        "imageId": row.image_id,
        "instanceState": state_of(row.state),
        "instanceType": row.instance_type,
        "launchTime": row.launched_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "placement": {"tenancy": "default"},
        "architecture": "x86_64",
        "amiLaunchIndex": 0,
        "monitoring": {"state": "disabled"},
        "tagSet": [
            {
                "key": tag["key"],
                "value": tag["value"],
                "resourceId": row.id,
                "resourceType": "instance",
            }
            for tag in row.tags
        ],
    }
    if row.state_reason:
        body["stateReason"] = {"code": "Server", "message": row.state_reason}
    return body


def _reservation(ask: Ask, rid: str, rows: list[Ec2Instance]) -> Body:
    return {
        "reservationId": rid,
        "ownerId": str(ask.settings.cloud_account_id),
        "groupSet": [],
        "instancesSet": [instance_body(ask, row) for row in rows],
    }


async def _owned(ask: Ask, node: Node, name: str = "InstanceId") -> list[Ec2Instance]:
    """The machines a call names. One that is not ours, or not there, fails the whole call, as EC2
    does."""
    ids = strings(node, name)
    if not ids:
        raise Refused("MissingParameter", "At least one instance ID is required.", 400)
    rows: list[Ec2Instance] = []
    for value in ids:
        if not is_instance_id(value):
            raise Refused(
                "InvalidInstanceID.Malformed", "That instance ID is not in the form EC2 uses.", 400
            )
        row = await ask.session.get(Ec2Instance, value)
        if row is None or row.key_id != ask.caller.key_id:
            raise NOT_FOUND
        rows.append(row)
    return rows


async def refresh(ask: Ask, row: Ec2Instance) -> None:
    """A running machine whose container has stopped is stopped; one whose container is gone is
    terminated."""
    if row.state != "running" or not ask.containers_on:
        return
    try:
        info = await ask.driver.inspect(row.container_id)
        if info["running"]:
            return
        row.state, row.state_reason = "stopped", "The machine's container has exited."
    except ContainerError:
        row.state, row.state_reason = (
            "terminated",
            "The machine's container is no longer on this machine.",
        )
    row.stopped_at = ask.now
    await ask.session.flush()


async def _still_there(ask: Ask, row: Ec2Instance) -> bool:
    try:
        await ask.driver.inspect(row.container_id)
    except ContainerError:
        return False
    return True


async def run_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    _need_containers(ask)
    p = ask.params
    _unserved(p, RUN_KEYS)
    _no_dry_run(p)
    # Any whole count is read here, so a count other than 1 gets the one-machine refusal below.
    if number(p, "MinCount", 1, INT_MAX) != 1 or number(p, "MaxCount", 1, INT_MAX) != 1:
        raise Refused(
            "UnsupportedOperation",
            "This machine starts one machine per call: send MinCount=1 and MaxCount=1.",
            400,
        )
    image = image_of(vm_settings(), text_of(p, "ImageId"))
    size, memory, cpus = size_of(text_of(p, "InstanceType"))
    tags: list[dict[str, str]] = []
    for spec_node in records(p, "TagSpecification"):
        if text_of(spec_node, "ResourceType") != "instance":
            raise Refused(
                "UnsupportedOperation", "Only tags on the instance are served on this machine.", 400
            )
        tags = _merged(tags, _tags(spec_node, "Tag"))
    token = text_of(p, "ClientToken")
    if token is not None:
        found = await ask.session.execute(
            select(Ec2Instance).where(
                Ec2Instance.key_id == ask.caller.key_id, Ec2Instance.client_token == token
            )
        )
        same = list(found.scalars())
        if same:
            return _reservation(ask, same[0].reservation_id, same)
    inst = instance_id()
    settings = ask.driver.settings
    spec = ContainerSpec(
        name="vm" + inst[2:],
        image=image,
        memory_mb=memory,
        cpus=cpus,
        pids=min(256, settings.container_max_pids),
        disk_mb=min(1024, settings.container_max_disk_mb),
        user=DEFAULT_USER,
    )
    try:
        started = await ask.driver.run(spec)
    except ContainerError as error:
        raise _driver_refusal(error) from None
    row = Ec2Instance(
        id=inst,
        reservation_id=reservation_id(),
        key_id=ask.caller.key_id,
        image_id=text_of(p, "ImageId") or "",
        instance_type=size,
        container_id=started.id,
        state="running",
        client_token=token,
        tags=tags,
        launched_at=ask.now,
    )
    try:
        ask.session.add(row)
        await ask.session.flush()
    except Exception:
        with suppress(ContainerError):
            await ask.driver.remove(started.id)
        raise
    return _reservation(ask, row.reservation_id, [row])


async def describe_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    p = ask.params
    _unserved(p, DESCRIBE_KEYS)
    _no_dry_run(p)
    if text_of(p, "MaxResults") or text_of(p, "NextToken"):
        raise Refused(
            "UnsupportedOperation",
            "Pages are not served on this machine: the list comes back whole.",
            400,
        )
    wanted = strings(p, "InstanceId")
    if any(not is_instance_id(value) for value in wanted):
        raise Refused(
            "InvalidInstanceID.Malformed", "That instance ID is not in the form EC2 uses.", 400
        )
    states, ids_filter = _filters(p)
    found = await ask.session.execute(
        select(Ec2Instance)
        .where(Ec2Instance.key_id == ask.caller.key_id)
        .order_by(Ec2Instance.launched_at, Ec2Instance.id)
    )
    rows = list(found.scalars())
    if wanted:
        known = {row.id for row in rows}
        if any(value not in known for value in wanted):
            raise NOT_FOUND
        rows = [row for row in rows if row.id in wanted]
    for row in rows:
        await refresh(ask, row)
    rows = [
        row
        for row in rows
        if (not states or row.state in states) and (not ids_filter or row.id in ids_filter)
    ]
    grouped: dict[str, list[Ec2Instance]] = {}
    for row in rows:
        grouped.setdefault(row.reservation_id, []).append(row)
    return {"reservationSet": [_reservation(ask, rid, members) for rid, members in grouped.items()]}


def _filters(p: Node) -> tuple[set[str], set[str]]:
    """The two filters served: instance-state-name and instance-id. Any other filter is refused."""
    states: set[str] = set()
    ids: set[str] = set()
    for item in records(p, "Filter"):
        name = text_of(item, "Name")
        if name not in FILTERS:
            raise Refused("UnsupportedOperation", "That filter is not served on this machine.", 400)
        values = set(strings(item, "Value"))
        if name == "instance-state-name":
            states |= values
        else:
            ids |= values
    return states, ids


async def _change(ask: Ask, rows: list[Ec2Instance], step: Any) -> list[Body]:
    """Runs one step for each machine. The answer has the state before the step and the state after
    it.

    The step finishes before the answer, so the state after it is the final one, not a passing one.
    """
    out: list[Body] = []
    for row in rows:
        before = row.state
        await step(row)
        out.append(
            {
                "instanceId": row.id,
                "currentState": state_of(row.state),
                "previousState": state_of(before),
            }
        )
    await ask.session.flush()
    return out


async def stop_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    _need_containers(ask)
    p = ask.params
    _unserved(p, STOP_KEYS)
    _no_dry_run(p)
    if flag(p, "Hibernate"):
        raise Refused("UnsupportedOperation", "Hibernate is not served on this machine.", 400)
    grace = 0 if flag(p, "Force") or flag(p, "SkipOsShutdown") else 10
    rows = await _owned(ask, p)

    async def stop(row: Ec2Instance) -> None:
        if row.state == "terminated":
            raise Refused(
                "IncorrectInstanceState",
                "The instance is terminated, so it cannot be stopped.",
                400,
            )
        if row.state != "running":
            return
        try:
            await ask.driver.stop(row.container_id, grace_s=grace)
        except ContainerError:
            if await _still_there(ask, row):
                raise
            raise Refused(
                "IncorrectInstanceState",
                "The machine's container is gone, so it cannot be stopped.",
                400,
            ) from None
        row.state, row.state_reason, row.stopped_at = "stopped", "User initiated", ask.now

    return {"instancesSet": await _change(ask, rows, stop)}


async def start_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    _need_containers(ask)
    p = ask.params
    _unserved(p, START_KEYS)
    _no_dry_run(p)
    if text_of(p, "AdditionalInfo"):
        raise Refused("UnsupportedOperation", "AdditionalInfo is not served on this machine.", 400)
    rows = await _owned(ask, p)

    async def start(row: Ec2Instance) -> None:
        if row.state == "terminated":
            raise Refused(
                "IncorrectInstanceState",
                "The instance is terminated, so it cannot be started.",
                400,
            )
        if row.state == "running":
            return
        try:
            await ask.driver.start(row.container_id)
        except ContainerError as error:
            if not await _still_there(ask, row):
                raise Refused(
                    "IncorrectInstanceState",
                    "The machine's container is gone: terminate it and run another.",
                    400,
                ) from None
            raise _driver_refusal(error) from None
        row.state, row.state_reason, row.stopped_at = "running", None, None

    return {"instancesSet": await _change(ask, rows, start)}


async def reboot_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    _need_containers(ask)
    p = ask.params
    _unserved(p, frozenset({"InstanceId", "DryRun"}))
    _no_dry_run(p)
    rows = await _owned(ask, p)
    for row in rows:
        if row.state != "running":
            raise Refused(
                "IncorrectInstanceState",
                "The instance is not running, so it cannot be rebooted.",
                400,
            )
        try:
            await ask.driver.stop(row.container_id, grace_s=10)
            await ask.driver.start(row.container_id)
        except ContainerError as error:
            raise _driver_refusal(error) from None
    return {}


async def terminate_instances(ask: Ask) -> Body:
    _key_may_run(ask)
    _need_containers(ask)
    p = ask.params
    _unserved(p, frozenset({"InstanceId", "DryRun"}))
    _no_dry_run(p)
    rows = await _owned(ask, p)

    async def terminate(row: Ec2Instance) -> None:
        if row.state == "terminated":
            return
        try:
            await ask.driver.remove(row.container_id)
        except ContainerError:
            if await _still_there(ask, row):
                raise
        row.state, row.state_reason, row.stopped_at = "terminated", "User initiated", ask.now

    return {"instancesSet": await _change(ask, rows, terminate)}


async def create_tags(ask: Ask) -> Body:
    _key_may_run(ask)
    p = ask.params
    _unserved(p, TAG_KEYS)
    _no_dry_run(p)
    rows = await _owned(ask, p, "ResourceId")
    new = _tags(p, "Tag")
    if not new:
        raise Refused("MissingParameter", "At least one tag is required.", 400)
    for row in rows:
        row.tags = _merged(list(row.tags), new)
    await ask.session.flush()
    return {}


async def delete_tags(ask: Ask) -> Body:
    _key_may_run(ask)
    p = ask.params
    _unserved(p, DELETE_TAG_KEYS)
    _no_dry_run(p)
    rows = await _owned(ask, p, "ResourceId")
    drop: list[tuple[str, str | None]] = []
    for item in records(p, "Tag"):
        key = text_of(item, "Key")
        if key is None:
            raise Refused("MissingParameter", "A tag to delete needs a Key.", 400)
        drop.append((key, text_of(item, "Value")))
    for row in rows:
        row.tags = [
            tag
            for tag in row.tags
            if not any(
                tag["key"] == key and (value is None or tag["value"] == value)
                for key, value in drop
            )
        ]
    await ask.session.flush()
    return {}


async def describe_tags(ask: Ask) -> Body:
    _key_may_run(ask)
    p = ask.params
    _unserved(p, DESCRIBE_TAG_KEYS)
    _no_dry_run(p)
    if text_of(p, "MaxResults") or text_of(p, "NextToken"):
        raise Refused(
            "UnsupportedOperation",
            "Pages are not served on this machine: the list comes back whole.",
            400,
        )
    wanted_ids: set[str] = set()
    wanted_keys: set[str] = set()
    for item in records(p, "Filter"):
        name = text_of(item, "Name")
        if name not in TAG_FILTERS:
            raise Refused("UnsupportedOperation", "That filter is not served on this machine.", 400)
        values = set(strings(item, "Value"))
        if name == "resource-type" and values - {"instance"}:
            raise Refused(
                "UnsupportedOperation", "Only tags on instances are served on this machine.", 400
            )
        if name == "resource-id":
            wanted_ids |= values
        elif name == "key":
            wanted_keys |= values
    found = await ask.session.execute(
        select(Ec2Instance).where(Ec2Instance.key_id == ask.caller.key_id)
    )
    tags: list[Body] = []
    for row in found.scalars():
        if wanted_ids and row.id not in wanted_ids:
            continue
        for tag in row.tags:
            if wanted_keys and tag["key"] not in wanted_keys:
                continue
            tags.append(
                {
                    "key": tag["key"],
                    "value": tag["value"],
                    "resourceId": row.id,
                    "resourceType": "instance",
                }
            )
    return {"tagSet": tags}

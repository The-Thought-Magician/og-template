"""Virtual machines on this machine (Microsoft.Compute/virtualMachines): each one is a container
with its size's CPU and memory.

Create or replace, read, list, change tags, start, power off, deallocate, restart, read the instance
view, list
sizes and delete are built. Empty data disks are driver volumes that stay with the machine on a
restart.
A machine has no network card and no login, so those calls are refused in the spec. The docs say
plainly that
a machine here is less separate than a real virtual machine.
"""

import uuid
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute.azure_containers_arm import (
    DOCKER_SAFE,
    check,
    list_json,
    may_use,
    only_keys,
    over_limit,
    refuse_unless,
    resource_id,
    tags_of,
)
from app.cloud.compute.azure_containers_run import ABSENT, RUNNING, STOPPED, UNKNOWN, Plan
from app.cloud.compute.azure_containers_store import count_rows, find, list_rows
from app.cloud.compute.azure_vms_spec import (
    MAX_DATA_DISKS,
    SIZES,
    Machine,
    clean_machine,
    machine_from_row,
    plan_machine,
    volume_names,
)
from app.cloud.compute.settings_azure_containers import (
    AzureContainersSettings,
    azure_containers_settings,
)
from app.cloud.compute.tables_azure_vms import CloudVirtualMachine
from app.cloud.containers import ContainerSettings

PROVIDER = "Microsoft.Compute"
KIND = "virtualMachines"
DEALLOCATED = "Deallocated"
POWER = {RUNNING: "running", STOPPED: "stopped", ABSENT: "stopped", UNKNOWN: "unknown"}
NAMESPACE = uuid.UUID("6f1c2a52-4d7e-5b1e-9f0a-3c8d2e7b1a40")


def _limits() -> tuple[AzureContainersSettings, ContainerSettings]:
    return azure_containers_settings(), run.driver().settings


def _power(row: CloudVirtualMachine, live: str) -> str:
    """The power state Azure shows: deallocated when asked for it, else what the driver reports."""
    if live != RUNNING and row.desired == DEALLOCATED:
        return "deallocated"
    return POWER.get(live, "unknown")


def _statuses(row: CloudVirtualMachine, live: str) -> list[dict[str, str]]:
    power = _power(row, live)
    return [
        {
            "code": "ProvisioningState/succeeded",
            "level": "Info",
            "displayStatus": "Provisioning succeeded",
        },
        {"code": f"PowerState/{power}", "level": "Info", "displayStatus": f"VM {power}"},
    ]


def vm_json(row: CloudVirtualMachine, live: str, instance: bool) -> dict[str, Any]:
    vm_id = resource_id(row.subscription_id, row.resource_group, PROVIDER, KIND, row.name)
    props: dict[str, Any] = {
        **row.body["properties"],
        "networkProfile": {"networkInterfaces": []},
        "vmId": str(uuid.uuid5(NAMESPACE, vm_id)),
        "provisioningState": "Succeeded",
    }
    if instance:
        props["instanceView"] = {"computerName": row.name, "statuses": _statuses(row, live)}
    return {
        "id": vm_id,
        "name": row.name,
        "type": f"{PROVIDER}/{KIND}",
        "location": row.location,
        "tags": row.tags,
        "properties": props,
    }


async def _find(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> CloudVirtualMachine:
    row = await find(call.session, CloudVirtualMachine, subscription, group.lower(), name.lower())
    if row is None or not may_use(caller.vm_prefix, row.name_key):
        raise Refused(
            "ResourceNotFound",
            f"The Resource 'Microsoft.Compute/virtualMachines/{name}' under resource group "
            f"'{group}' was not found.",
            404,
        )
    return row


def _plan(call: Call, row: CloudVirtualMachine) -> Plan:
    settings, limits = _limits()
    machine = machine_from_row(row.body, settings)
    return plan_machine(row.name, machine, settings, limits)


async def list_vms(
    call: Call, caller: Any, subscription: str, group: str | None, instance: bool = False
) -> dict[str, Any]:
    rows = await list_rows(
        call.session, CloudVirtualMachine, subscription, group.lower() if group else None
    )
    items = [
        vm_json(row, await run.live_state(run.driver_name(row.name)), instance)
        for row in rows
        if may_use(caller.vm_prefix, row.name_key)
    ]
    return list_json(items)


async def list_vms_in_location(
    call: Call, caller: Any, subscription: str, location: str
) -> dict[str, Any]:
    rows = await list_rows(call.session, CloudVirtualMachine, subscription, None)
    items = [
        vm_json(row, await run.live_state(run.driver_name(row.name)), False)
        for row in rows
        if row.location == location and may_use(caller.vm_prefix, row.name_key)
    ]
    return list_json(items)


async def get_vm(
    call: Call, caller: Any, subscription: str, group: str, name: str, instance: bool
) -> dict[str, Any]:
    row = await _find(call, caller, subscription, group, name)
    return vm_json(row, await run.live_state(run.driver_name(name)), instance)


async def instance_view(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> dict[str, Any]:
    row = await _find(call, caller, subscription, group, name)
    live = await run.live_state(run.driver_name(name))
    return {"computerName": row.name, "statuses": _statuses(row, live)}


async def put_vm(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    """Creates a machine and starts it, as Azure does. Replacing one runs it again from the new
    body."""
    settings, limits = _limits()
    run.require_containers()
    check(DOCKER_SAFE, name, "virtual machine name")
    refuse_unless(
        may_use(caller.vm_prefix, name.lower()),
        "AuthorizationFailed",
        "This key may not use that machine name.",
    )
    machine: Machine = clean_machine(body, settings)
    row = await find(call.session, CloudVirtualMachine, subscription, group.lower(), name.lower())
    if row is None:
        over_limit(
            await count_rows(call.session, CloudVirtualMachine),
            settings.cloud_azure_vms_max,
            "virtual machines",
        )
    elif row.size != machine.size:
        raise Refused(
            "OperationNotAllowed",
            "Changing the size of a machine is not built on this machine: delete it and create it "
            "again.",
            409,
        )
    plan = plan_machine(name, machine, settings, limits)
    if row is None:
        row = CloudVirtualMachine(
            subscription_id=subscription,
            resource_group=group,
            resource_group_key=group.lower(),
            name=name,
            name_key=name.lower(),
            generation=1,
        )
        call.session.add(row)
        status = 201
    else:
        # A data disk that the new body no longer has is removed with its volume; the others keep
        # their data.
        stale = [short for short in volume_names(name, row.body) if short not in plan.volumes]
        await run.remove(run.driver_name(name), stale)
        status = 200
    row.location = machine.body["location"]
    row.size = machine.size
    row.tags = machine.body["tags"]
    row.body = machine.body
    row.driver_name = run.driver_name(name)
    row.desired = RUNNING
    await call.session.flush()
    ref = await run.bring_up(plan)
    return status, vm_json(row, await run.live_state(ref), False)


async def patch_vm(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    only_keys(body, frozenset({"tags"}), "A virtual machine update")
    row = await _find(call, caller, subscription, group, name)
    row.tags = tags_of(body.get("tags"))
    await call.session.flush()
    return vm_json(row, await run.live_state(run.driver_name(name)), False)


async def delete_vm(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    await run.remove(run.driver_name(name), volume_names(name, row.body))
    await call.session.delete(row)
    await call.session.flush()


async def start_vm(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = RUNNING
    await run.bring_up(_plan(call, row))


async def power_off_vm(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = STOPPED
    await run.stop(run.driver_name(name))


async def deallocate_vm(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = DEALLOCATED
    await run.stop(run.driver_name(name))


async def restart_vm(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = RUNNING
    await run.remove(run.driver_name(name), [])
    await run.bring_up(_plan(call, row))


def sizes_json() -> dict[str, Any]:
    """Every size this machine builds, as Azure's size list shows a size: its name, its cores and
    its memory."""
    return list_json(
        [
            {
                "name": name,
                "numberOfCores": cores,
                "memoryInMB": memory,
                "maxDataDiskCount": MAX_DATA_DISKS,
            }
            for name, (cores, memory) in sorted(SIZES.items())
        ]
    )

"""The calls on Compute Engine instances, zones, machine types and zone operations, one handler per
call.

Each handler checks its own rules and raises a refusal with Google's status and one plain sentence.
A call that this
machine does not build is refused by name, never accepted and ignored. Every change finishes in the
caller's
transaction, and the operation it returns is already DONE, as Google's is for a change that
finished.
"""

import base64
import hashlib
from dataclasses import dataclass
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import google_vms_run as run
from app.cloud.compute import google_vms_store as store
from app.cloud.compute.amazon_containers_common import current_driver
from app.cloud.compute.google_vms_spec import (
    BASE,
    MACHINE_TYPES,
    Clean,
    clean_from_row,
    clean_instance,
    driver_name,
    labels_of,
    machine_type_json,
    machine_type_of,
    metadata_of,
    spec_of,
    tags_of,
    volume_sizes,
    zones_of,
)
from app.cloud.compute.settings_google_vms import GoogleVmsSettings
from app.cloud.compute.tables_google_vms import CloudGceInstance
from app.cloud.topics import google_values as v

_SETTINGS: GoogleVmsSettings | None = None
SUSPEND = "Suspending a machine is not built on this machine: a box here cannot keep its memory."
MAX_LOG_TAIL = 2000


def settings() -> GoogleVmsSettings:
    """The service's settings, read once. A test sets its own with `use_settings`."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = GoogleVmsSettings()
    return _SETTINGS


def use_settings(value: GoogleVmsSettings | None) -> None:
    global _SETTINGS
    _SETTINGS = value


@dataclass(frozen=True)
class Scope:
    """Who asks, in which project, and in which zone. `zone` is empty for the calls that do not name
    one."""

    call: Call
    caller: Caller
    project: str
    zone: str


def may(caller: Caller, name: str) -> bool:
    """A key may use the instances whose name starts with its prefix. No prefix means no instance at
    all."""
    prefix = caller.vm_prefix
    return prefix is not None and name.startswith(prefix)


def fingerprint(value: Any) -> str:
    """A short tag of a stored value. Google's calls send it back to say which version they
    changed."""
    return base64.urlsafe_b64encode(hashlib.sha256(repr(value).encode()).digest()[:8]).decode()


def _check_zone(scope: Scope) -> None:
    if scope.zone not in zones_of(settings()):
        raise v.missing(f"The zone {scope.zone} was not found.")


def _instance_path(scope: Scope, name: str) -> str:
    return f"projects/{scope.project}/zones/{scope.zone}/instances/{name}"


async def _find(scope: Scope, name: str) -> CloudGceInstance:
    row = await store.instance_of(scope.call.session, scope.project, scope.zone, name)
    if row is None or not may(scope.caller, name):
        raise v.missing(f"The resource '{_instance_path(scope, name)}' was not found.")
    return row


async def _state(row: CloudGceInstance) -> str | None:
    """RUNNING, STOPPED or ABSENT for the box, read now; None when the driver is off."""
    if row.driver_name is None:
        return run.ABSENT
    return await run.state(row.driver_name)


async def _running(row: CloudGceInstance) -> bool:
    live = await _state(row)
    return row.status == "RUNNING" if live is None else live == run.RUNNING


def instance_json(row: CloudGceInstance, project: str, live: str | None) -> dict[str, Any]:
    """The instance as Google shows it. Its status is read from the box when the driver is on, else
    as last set."""
    body = row.body
    metadata: dict[str, str] = body.get("metadata", {})
    tags: list[str] = body.get("tags", [])
    labels: dict[str, str] = body.get("labels", {})
    status = row.status if live is None else ("RUNNING" if live == run.RUNNING else "TERMINATED")
    disk = body["disks"][0]
    return {
        "kind": "compute#instance",
        "name": row.name,
        "description": body.get("description", ""),
        "zone": f"{BASE}/projects/{project}/zones/{row.zone}",
        "status": status,
        "machineType": f"{BASE}/projects/{project}/{body['machineType']}",
        "creationTimestamp": row.created_at.isoformat() if row.created_at else "",
        "selfLink": f"{BASE}/projects/{project}/zones/{row.zone}/instances/{row.name}",
        "labels": labels,
        "labelFingerprint": fingerprint(labels),
        "metadata": {
            "kind": "compute#metadata",
            "fingerprint": fingerprint(metadata),
            "items": [{"key": key, "value": value} for key, value in metadata.items()],
        },
        "tags": {"items": tags, "fingerprint": fingerprint(tags)},
        "networkInterfaces": [
            {"kind": "compute#networkInterface", "name": f"nic{n}", **nic}
            for n, nic in enumerate(body.get("networkInterfaces", []))
        ],
        "disks": [
            {
                "kind": "compute#attachedDisk",
                "type": "PERSISTENT",
                "mode": "READ_WRITE",
                "boot": True,
                "autoDelete": True,
                "deviceName": row.name,
                "index": 0,
                "diskSizeGb": str(disk.get("initializeParams", {}).get("diskSizeGb", "")),
            },
            *[
                {
                    "kind": "compute#attachedDisk",
                    "type": "PERSISTENT",
                    "mode": "READ_WRITE",
                    "boot": False,
                    "autoDelete": True,
                    "deviceName": f"{row.name}-d{number}",
                    "index": number,
                    "diskSizeGb": str(extra["initializeParams"]["diskSizeGb"]),
                }
                for number, extra in enumerate(body["disks"][1:], start=1)
            ],
        ],
        "deletionProtection": bool(body.get("deletionProtection", False)),
    }


async def _view(scope: Scope, row: CloudGceInstance) -> dict[str, Any]:
    return instance_json(row, scope.project, await _state(row))


async def _done(scope: Scope, op_type: str, row: CloudGceInstance) -> dict[str, Any]:
    target = f"{BASE}/projects/{scope.project}/zones/{scope.zone}/instances/{row.name}"
    op = store.new_operation(
        scope.call.session, scope.project, scope.zone, op_type, row.name, target
    )
    await scope.call.session.flush()
    return store.operation_json(op, scope.call.now)


# Instance lifecycle
# -------------------------------------------------------------------------------------


def _row(scope: Scope, clean: Clean) -> CloudGceInstance:
    return CloudGceInstance(
        project=scope.project,
        zone=scope.zone,
        name=clean.body["name"],
        machine_type=clean.machine_type,
        status="PROVISIONING",
        body=clean.body,
    )


async def _make_box(scope: Scope, row: CloudGceInstance, clean: Clean) -> None:
    spec = spec_of(
        scope.project, scope.zone, row.name, clean, current_driver().settings, settings()
    )
    row.driver_name = spec.name
    await run.make(spec, volume_sizes(spec.name, clean.body))
    row.status = "RUNNING"


async def _drop_box(row: CloudGceInstance) -> None:
    """Removes the stopped box. A stopped box keeps the CPU and memory it was made with, so a new
    machine type needs a new box."""
    if row.driver_name:
        await run.remove(row.driver_name)
    row.driver_name = None


async def _start_box(scope: Scope, row: CloudGceInstance) -> None:
    """Starts the stored box. A box the driver no longer has is made again from the stored body."""
    if await _state(row) == run.STOPPED:
        await run.start(row.driver_name or "")
    else:
        await _make_box(scope, row, clean_from_row(row.body, row.machine_type, settings()))
    row.status = "RUNNING"


async def insert(scope: Scope, body: dict[str, Any]) -> dict[str, Any]:
    """Creates a machine and starts it, as Google does. The row is kept only when the box starts."""
    _check_zone(scope)
    run.require_box()
    cfg = settings()
    clean = clean_instance(body, scope.zone, cfg)
    name = clean.body["name"]
    if not may(scope.caller, name):
        raise Refused("PERMISSION_DENIED", "This key may not use that instance name.", 403)
    if await store.instance_of(scope.call.session, scope.project, scope.zone, name) is not None:
        raise v.exists(f"The resource '{_instance_path(scope, name)}' already exists.")
    if await store.count_instances(scope.call.session) >= cfg.google_vms_max:
        raise Refused(
            "RESOURCE_EXHAUSTED",
            f"This machine already has {cfg.google_vms_max} machines, the most allowed.",
            429,
        )
    row = _row(scope, clean)
    scope.call.session.add(row)
    await scope.call.session.flush()
    await _make_box(scope, row, clean)
    return await _done(scope, "insert", row)


async def exists(scope: Scope, name: str) -> None:
    """Raises the cloud's not-found when the instance is not there for this key."""
    await _find(scope, name)


async def get(scope: Scope, name: str) -> dict[str, Any]:
    return await _view(scope, await _find(scope, name))


async def list_(scope: Scope, query: dict[str, str]) -> dict[str, Any]:
    _check_zone(scope)
    rows = await store.instances_in(scope.call.session, scope.project, scope.zone)
    page, more = store.page_of(
        [row for row in rows if may(scope.caller, row.name)], lambda row: row.name, query
    )
    items = [await _view(scope, row) for row in page]
    return {"kind": "compute#instanceList", "id": "", "items": items, **more}


async def aggregated(scope: Scope) -> dict[str, Any]:
    """Every zone this machine answers for, with the machines of each zone that the key may see."""
    rows = await store.instances_in(scope.call.session, scope.project, None)
    groups: dict[str, Any] = {}
    for zone in zones_of(settings()):
        zone_scope = Scope(scope.call, scope.caller, scope.project, zone)
        mine = [
            await _view(zone_scope, row)
            for row in rows
            if row.zone == zone and may(scope.caller, row.name)
        ]
        groups[f"zones/{zone}"] = (
            {"instances": mine} if mine else {"warning": {"code": "NO_RESULTS_ON_PAGE"}}
        )
    return {"kind": "compute#instanceAggregatedList", "items": groups}


async def delete(scope: Scope, name: str) -> dict[str, Any]:
    row = await _find(scope, name)
    if row.body.get("deletionProtection"):
        raise v.precondition(
            "The instance has deletion protection on: turn it off before it is deleted."
        )
    if row.driver_name:
        await run.remove(row.driver_name)
    for short in volume_sizes(driver_name(scope.project, scope.zone, name), row.body):
        await run.remove_volume(short)
    await scope.call.session.delete(row)
    await scope.call.session.flush()
    return await _done(scope, "delete", row)


async def start(scope: Scope, name: str) -> dict[str, Any]:
    row = await _find(scope, name)
    run.require_box()
    if await _state(row) == run.RUNNING:
        raise v.precondition("The instance is already running.")
    await _start_box(scope, row)
    return await _done(scope, "start", row)


async def stop(scope: Scope, name: str) -> dict[str, Any]:
    row = await _find(scope, name)
    run.require_box()
    if await _state(row) != run.RUNNING:
        raise v.precondition("The instance is not running.")
    await run.stop(row.driver_name or "", settings().google_vms_grace_s)
    row.status = "TERMINATED"
    return await _done(scope, "stop", row)


async def reset(scope: Scope, name: str) -> dict[str, Any]:
    row = await _find(scope, name)
    run.require_box()
    if await _state(row) == run.RUNNING:
        await run.stop(row.driver_name or "", settings().google_vms_grace_s)
    await _start_box(scope, row)
    return await _done(scope, "reset", row)


async def resume(scope: Scope, name: str) -> None:
    await _find(scope, name)
    raise v.later(SUSPEND)


# Changes to a stored instance
# -----------------------------------------------------------------------------


async def _edit(scope: Scope, name: str, op_type: str, change: dict[str, Any]) -> dict[str, Any]:
    """Applies the changed keys to the stored body, then answers with the operation."""
    row = await _find(scope, name)
    row.body = {**row.body, **change}
    await scope.call.session.flush()
    return await _done(scope, op_type, row)


def _check_fingerprint(current: Any, sent: Any, what: str) -> None:
    if sent is not None and sent != fingerprint(current):
        raise v.precondition(
            f"The {what} changed since it was read: read it again and send it again."
        )


async def set_metadata(scope: Scope, name: str, body: dict[str, Any]) -> dict[str, Any]:
    row = await _find(scope, name)
    _check_fingerprint(row.body.get("metadata", {}), body.get("fingerprint"), "metadata")
    return await _edit(
        scope, name, "setMetadata", {"metadata": metadata_of({"items": body.get("items", [])})}
    )


async def set_labels(scope: Scope, name: str, body: dict[str, Any]) -> dict[str, Any]:
    row = await _find(scope, name)
    _check_fingerprint(row.body.get("labels", {}), body.get("labelFingerprint"), "labels")
    return await _edit(scope, name, "setLabels", {"labels": labels_of(body.get("labels"))})


async def set_tags(scope: Scope, name: str, body: dict[str, Any]) -> dict[str, Any]:
    row = await _find(scope, name)
    _check_fingerprint(row.body.get("tags", []), body.get("fingerprint"), "tags")
    return await _edit(scope, name, "setTags", {"tags": tags_of(body)})


async def set_deletion_protection(scope: Scope, name: str, query: dict[str, str]) -> dict[str, Any]:
    flag = query.get("deletionProtection", "").lower()
    if flag not in ("true", "false"):
        raise v.bad("deletionProtection is true or false.")
    return await _edit(scope, name, "setDeletionProtection", {"deletionProtection": flag == "true"})


async def set_machine_type(scope: Scope, name: str, body: dict[str, Any]) -> dict[str, Any]:
    row = await _find(scope, name)
    if await _running(row):
        raise v.precondition("The machine type can be changed only while the instance is stopped.")
    machine = machine_type_of(body.get("machineType"))
    if machine != row.machine_type:
        await _drop_box(row)
    row.machine_type = machine
    return await _edit(
        scope, name, "setMachineType", {"machineType": f"zones/{scope.zone}/machineTypes/{machine}"}
    )


async def update(scope: Scope, name: str, body: dict[str, Any]) -> dict[str, Any]:
    """Replaces the parts that need no hardware. A change of disks or network needs hardware, so it
    is refused."""
    row = await _find(scope, name)
    if body.get("name", name) != name:
        raise v.later("Renaming an instance is not built on this machine.")
    clean = clean_instance({**body, "name": name}, scope.zone, settings())
    if clean.body["disks"] != row.body.get("disks") or clean.body[
        "networkInterfaces"
    ] != row.body.get("networkInterfaces"):
        raise v.later(
            "Changing the disks or the network of an instance is not built on this machine."
        )
    if clean.machine_type != row.machine_type:
        if await _running(row):
            raise v.precondition(
                "The machine type can be changed only while the instance is stopped."
            )
        await _drop_box(row)
    row.machine_type = clean.machine_type
    keys = ("machineType", "labels", "metadata", "tags", "deletionProtection", "description")
    return await _edit(scope, name, "update", {key: clean.body[key] for key in keys})


async def serial_port(scope: Scope, name: str, query: dict[str, str]) -> dict[str, Any]:
    """The box's output from a start position, which is what a machine's serial port shows here."""
    row = await _find(scope, name)
    text = await run.logs(row.driver_name, MAX_LOG_TAIL) if row.driver_name else ""
    raw = query.get("start", "0") or "0"
    if not raw.isdigit():
        raise v.bad("start must be a whole number from 0.")
    start_at = v.whole(int(raw), "start", 0, len(text) + 1, 0)
    return {"contents": text[start_at:], "start": start_at, "next": len(text)}


# Zones, machine types and operations
# -----------------------------------------------------------------------


def zone_json(project: str, zone: str) -> dict[str, Any]:
    return {
        "kind": "compute#zone",
        "name": zone,
        "status": "UP",
        "region": f"{BASE}/projects/{project}/regions/{zone.rsplit('-', 1)[0]}",
        "selfLink": f"{BASE}/projects/{project}/zones/{zone}",
    }


def zone_get(scope: Scope) -> dict[str, Any]:
    _check_zone(scope)
    return zone_json(scope.project, scope.zone)


def zone_list(scope: Scope) -> dict[str, Any]:
    return {
        "kind": "compute#zoneList",
        "items": [zone_json(scope.project, zone) for zone in zones_of(settings())],
    }


def machine_type_get(scope: Scope, name: str) -> dict[str, Any]:
    _check_zone(scope)
    if name not in MACHINE_TYPES:
        raise v.missing(
            f"The resource 'projects/{scope.project}/zones/{scope.zone}/machineTypes/{name}' was "
            f"not found."
        )
    return machine_type_json(name, scope.zone, scope.project)


def machine_type_list(scope: Scope) -> dict[str, Any]:
    _check_zone(scope)
    return {
        "kind": "compute#machineTypeList",
        "items": [machine_type_get(scope, name) for name in sorted(MACHINE_TYPES)],
    }


def machine_type_aggregated(scope: Scope) -> dict[str, Any]:
    groups = {
        f"zones/{zone}": {
            "machineTypes": [
                machine_type_json(name, zone, scope.project) for name in sorted(MACHINE_TYPES)
            ]
        }
        for zone in zones_of(settings())
    }
    return {"kind": "compute#machineTypeAggregatedList", "items": groups}


async def operation_get(scope: Scope, name: str) -> dict[str, Any]:
    row = await store.operation_of(scope.call.session, scope.project, scope.zone, name)
    if row is None:
        raise v.missing(f"The resource 'operations/{name}' was not found.")
    return store.operation_json(row, scope.call.now)


async def operation_list(scope: Scope) -> dict[str, Any]:
    _check_zone(scope)
    rows = await store.operations_in(scope.call.session, scope.project, scope.zone)
    return {
        "kind": "compute#operationList",
        "items": [store.operation_json(row, scope.call.now) for row in rows],
    }


async def operation_delete(scope: Scope, name: str) -> None:
    row = await store.operation_of(scope.call.session, scope.project, scope.zone, name)
    if row is not None:
        await scope.call.session.delete(row)
        await scope.call.session.flush()

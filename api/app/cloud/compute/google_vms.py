"""The Compute Engine calls for virtual machines (v1, REST): instances, zones, machine types and
zone operations.

The request is claimed by its path, `/compute/v1/projects/`, which no other Google part uses. The
router checks the
service switch first, then the key, then the route. A call this machine does not build is refused
with Google's
error shape and one plain sentence; a path that names nothing in Compute Engine v1 is a 404. The
calls are in
docs/cloud/compute-google-vms.md, and what is not confirmed there is marked.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.compute import google_vms_calls as calls
from app.cloud.compute.google_vms_spec import INSTANCE_NAME, PROJECT, ZONE
from app.cloud.topics import google_values as v

ROOT = "/compute/v1/"
OFF = "Compute Engine machines are off on this machine: set GOOGLE_VMS_ENABLED=true to use them."
UNKNOWN = "No such call exists in Compute Engine v1 on this machine."
OPERATION = re.compile(r"operation-[a-f0-9]{32}")
# Calls of an instance that this machine does not build, named so that the refusal says which one
# was asked.
LATER_ACTIONS = frozenset(
    {
        "setName",
        "suspend",
        "getIamPolicy",
        "setIamPolicy",
        "testIamPermissions",
        "attachDisk",
        "detachDisk",
        "addAccessConfig",
        "deleteAccessConfig",
        "updateAccessConfig",
        "addNetworkInterface",
        "deleteNetworkInterface",
        "updateNetworkInterface",
        "setScheduling",
        "setServiceAccount",
        "setSecurityPolicy",
        "setMinCpuPlatform",
        "setDiskAutoDelete",
        "setMachineResources",
        "setShieldedInstanceIntegrityPolicy",
        "updateShieldedInstanceConfig",
        "getShieldedInstanceIdentity",
        "updateDisplayDevice",
        "getScreenshot",
        "getGuestAttributes",
        "getEffectiveFirewalls",
        "listReferrers",
        "addResourcePolicies",
        "removeResourcePolicies",
        "performMaintenance",
        "simulateMaintenanceEvent",
        "sendDiagnosticInterrupt",
        "reportHostAsFaulty",
        "startWithEncryptionKey",
    }
)
# The actions that change a stored instance, and the handler of each.
EDITS = {
    "setMetadata": calls.set_metadata,
    "setLabels": calls.set_labels,
    "setTags": calls.set_tags,
    "setMachineType": calls.set_machine_type,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(ROOT + "projects/") and google_hosts.only(headers, "compute")


def _body(raw: bytes) -> dict[str, Any]:
    return v.parse(raw)


async def answer(call: Call) -> Response:
    if not calls.settings().google_vms_enabled:
        raise v.precondition(OFF)
    parts = call.request.raw_path[len(ROOT) :].split("/")
    if len(parts) < 3 or parts[0] != "projects" or PROJECT.fullmatch(parts[1]) is None:
        raise v.missing(UNKNOWN)
    caller = await auth.google_caller(call, "compute")  # raises Refused when the token is wrong
    query = v.query_of(call.request.query)
    body = _body(call.request.body) if call.request.method in ("POST", "PUT", "PATCH") else {}
    scope = calls.Scope(call, caller, parts[1], "")
    result = await _route(scope, call.request.method, parts[2:], query, body)
    if result is None:
        return Response(status_code=204)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    body = {"error": {"code": refused.status, "message": refused.message, "status": refused.code}}
    return Response(json.dumps(body), refused.status, media_type="application/json")


async def _route(
    scope: calls.Scope, method: str, rest: list[str], query: dict[str, str], body: dict[str, Any]
) -> Any:
    if rest[0] == "aggregated" and len(rest) == 2 and method == "GET":
        if rest[1] == "instances":
            return await calls.aggregated(scope)
        if rest[1] == "machineTypes":
            return calls.machine_type_aggregated(scope)
        raise v.missing(UNKNOWN)
    if rest[0] != "zones":
        raise v.missing(UNKNOWN)
    if len(rest) == 1:
        if method == "GET":
            return calls.zone_list(scope)
        raise v.missing(UNKNOWN)
    if ZONE.fullmatch(rest[1]) is None:
        raise v.missing(UNKNOWN)
    zoned = calls.Scope(scope.call, scope.caller, scope.project, rest[1])
    tail = rest[2:]
    if not tail:
        if method == "GET":
            return calls.zone_get(zoned)
        raise v.missing(UNKNOWN)
    if tail[0] == "instances":
        return await _instances(zoned, method, tail[1:], query, body)
    if tail[0] == "machineTypes":
        return await _machine_types(zoned, method, tail[1:])
    if tail[0] == "operations":
        return await _operations(zoned, method, tail[1:])
    raise v.missing(UNKNOWN)


async def _instances(
    scope: calls.Scope, method: str, rest: list[str], query: dict[str, str], body: dict[str, Any]
) -> Any:
    if not rest:
        if method == "POST":
            return await calls.insert(scope, body)
        if method == "GET":
            return await calls.list_(scope, query)
        raise v.missing(UNKNOWN)
    name = rest[0]
    if INSTANCE_NAME.fullmatch(name) is None:
        raise v.missing(UNKNOWN)
    if len(rest) == 1:
        return await _instance(scope, method, name, query, body)
    if len(rest) != 2:
        raise v.missing(UNKNOWN)
    return await _instance_action(scope, method, name, rest[1], query, body)


async def _instance(
    scope: calls.Scope, method: str, name: str, query: dict[str, str], body: dict[str, Any]
) -> Any:
    if method == "GET":
        return await calls.get(scope, name)
    if method == "PUT":
        return await calls.update(scope, name, body)
    if method == "DELETE":
        return await calls.delete(scope, name)
    raise v.missing(UNKNOWN)


async def _instance_action(
    scope: calls.Scope,
    method: str,
    name: str,
    action: str,
    query: dict[str, str],
    body: dict[str, Any],
) -> Any:
    if action in LATER_ACTIONS:
        await calls.exists(scope, name)  # a name that is not there is a 404, before the refusal
        raise v.later(f"{action} is not built on this machine.")
    if action == "serialPort" and method == "GET":
        return await calls.serial_port(scope, name, query)
    if method != "POST":
        raise v.missing(UNKNOWN)
    if action in EDITS:
        return await EDITS[action](scope, name, body)
    if action == "setDeletionProtection":
        return await calls.set_deletion_protection(scope, name, query)
    handlers = {
        "start": calls.start,
        "stop": calls.stop,
        "reset": calls.reset,
        "resume": calls.resume,
    }
    if action in handlers:
        return await handlers[action](scope, name)
    raise v.missing(UNKNOWN)


async def _machine_types(scope: calls.Scope, method: str, rest: list[str]) -> Any:
    if method != "GET":
        raise v.missing(UNKNOWN)
    if not rest:
        return calls.machine_type_list(scope)
    if len(rest) == 1:
        return calls.machine_type_get(scope, rest[0])
    raise v.missing(UNKNOWN)


async def _operations(scope: calls.Scope, method: str, rest: list[str]) -> Any:
    if not rest:
        if method == "GET":
            return await calls.operation_list(scope)
        raise v.missing(UNKNOWN)
    name = rest[0]
    if OPERATION.fullmatch(name) is None:
        raise v.missing(UNKNOWN)
    if len(rest) == 1:
        if method == "GET":
            return await calls.operation_get(scope, name)
        if method == "DELETE":
            await calls.operation_delete(scope, name)
            return None
        raise v.missing(UNKNOWN)
    if rest[1:] == ["wait"] and method == "POST":
        return await calls.operation_get(scope, name)
    raise v.missing(UNKNOWN)

"""Routes of the Azure container and machine calls: which path is which resource, which call does
what, and which
calls are refused with the cloud's code.

The server asks `matches` before it calls `answer`, so each path is claimed by exactly one part.
Calls that this
machine does not build (exec, revisions, profiles, disks and the rest) are claimed and refused here,
so they are
never sent on to another part and never accepted.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote

from starlette.responses import JSONResponse, Response

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_containers_aca as aca
from app.cloud.compute import azure_containers_aci as aci
from app.cloud.compute import azure_vms as vms
from app.cloud.compute.azure_containers_arm import (
    API_VERSIONS,
    RESOURCE_GROUP,
    SUBSCRIPTION,
    api_version_ok,
    arm_caller,
    check,
    json_body,
)
from app.cloud.compute.azure_containers_arm import render as render
from app.cloud.compute.settings_azure_containers import azure_containers_settings

# The ARM kinds that this part claims, per provider. Anything else is another part's or nobody's.
KINDS: dict[str, frozenset[str]] = {
    "Microsoft.App": frozenset({"containerApps", "managedEnvironments"}),
    "Microsoft.ContainerInstance": frozenset(
        {"containerGroups", "containerGroupProfiles", "ngroups", "operations", "locations"}
    ),
    "Microsoft.Compute": frozenset({"virtualMachines"}),
}
MACHINE_KIND = "virtualMachines"
NOT_BUILT = (
    "is not built on this machine: a call that needs a network, a login or a real cloud is refused."
)
SWITCH_OFF = (
    "Azure container calls are off on this machine: set CLOUD_AZURE_CONTAINERS=true to use them."
)
SWITCH_VMS_OFF = (
    "Virtual machine calls are off on this machine: set CLOUD_AZURE_VMS=true to use them."
)
INTERNAL = Refused("InternalError", "The call failed on this machine. Try again later.", 500)
STORE = Refused(
    "InvalidRequestContent", "A name or a value has a character this machine does not store.", 400
)


@dataclass(frozen=True)
class Route:
    provider: str
    subscription: str
    group: str | None
    kind: str
    name: str | None
    action: str | None
    location: str | None
    extra: tuple[str, ...]


@dataclass(frozen=True)
class Reply:
    status: int
    payload: Any | None


def parse(raw_path: str) -> Route | None:
    """Splits an ARM path into its parts. Returns None for a path that is not of this shape."""
    segs = [unquote(seg) for seg in raw_path.split("/")]
    if len(segs) < 5 or segs[0] != "" or segs[1] != "subscriptions":
        return None
    sub = segs[2]
    i = 3
    group = None
    if segs[i] == "resourceGroups":
        if i + 2 >= len(segs):
            return None
        group = segs[i + 1]
        i += 2
    if i + 1 >= len(segs) or segs[i] != "providers":
        return None
    provider = segs[i + 1]
    rest = segs[i + 2 :]
    if provider not in API_VERSIONS or not rest or not rest[0]:
        return None
    if rest[0] == "locations" and len(rest) == 3 and rest[2] == MACHINE_KIND and group is None:
        return Route(provider, sub, None, MACHINE_KIND, None, None, rest[1], ())
    kind = rest[0]
    name = rest[1] if len(rest) > 1 else None
    action = rest[2] if len(rest) > 2 else None
    extra = tuple(rest[3:])
    return Route(provider, sub, group, kind, name, action, None, extra)


def matches(raw_path: str, query: str, headers: Any) -> bool:
    """Whether this part claims the call: a known provider and a kind of resource that this part
    serves."""
    route = parse(raw_path)
    return route is not None and route.kind in KINDS.get(route.provider, frozenset())


def _tail(query: dict[str, list[str]]) -> int:
    try:
        return int(query.get("tail", ["200"])[0])
    except ValueError:
        raise Refused(
            "InvalidRequestContent", "The tail is a whole number of lines.", 400
        ) from None


def _refuse_not_built(what: str) -> Refused:
    return Refused("NotSupported", f"{what} {NOT_BUILT}", 400)


def _switch(route: Route) -> None:
    settings = azure_containers_settings()
    if route.kind == MACHINE_KIND:
        if not settings.cloud_azure_vms:
            raise Refused("ServiceUnavailable", SWITCH_VMS_OFF, 503)
    elif not settings.cloud_azure_containers:
        raise Refused("ServiceUnavailable", SWITCH_OFF, 503)


async def answer(call: Call) -> Response:
    """One call, answered in the shape Azure uses. A refusal is raised, so the caller's transaction
    is undone."""
    route = parse(call.request.raw_path)
    if route is None:
        raise Refused(
            "InvalidResourceType", "This path is not a resource this machine serves.", 400
        )
    query = parse_qs(call.request.query)
    api_version_ok(route.provider, (query.get("api-version") or [None])[0])
    check(SUBSCRIPTION, route.subscription, "subscription id")
    if route.group is not None:
        check(RESOURCE_GROUP, route.group, "resource group name")
    _switch(route)
    caller = await arm_caller(call)
    reply = await _dispatch(call, caller, route, query)
    return _response(reply, call.request.request_id)


def _response(reply: Reply, request_id: str) -> Response:
    headers = {"x-ms-request-id": request_id}
    if reply.payload is None:
        return Response(status_code=reply.status, headers=headers)
    return JSONResponse(reply.payload, status_code=reply.status, headers=headers)


async def _dispatch(call: Call, caller: Any, route: Route, query: dict[str, list[str]]) -> Reply:
    method = call.request.method
    if route.kind == "containerApps":
        return await _apps(call, caller, route, method, query)
    if route.kind == "managedEnvironments":
        return await _envs(call, caller, route, method)
    if route.kind == "containerGroups":
        return await _groups(call, caller, route, method, query)
    if route.kind == MACHINE_KIND:
        return await _machines(call, caller, route, method, query)
    if route.kind in ("containerGroupProfiles", "ngroups", "operations", "locations"):
        raise _refuse_not_built(f"The {route.kind} calls")
    raise Refused("InvalidResourceType", "This resource is not served on this machine.", 400)


def _require_group(route: Route) -> str:
    if route.group is None:
        raise Refused("InvalidResourceType", "This call needs a resource group in its path.", 400)
    return route.group


async def _apps(
    call: Call, caller: Any, route: Route, method: str, query: dict[str, list[str]]
) -> Reply:
    sub = route.subscription
    if route.name is None:
        if method != "GET":
            raise _refuse_not_built(f"{method} on a list of apps")
        return Reply(200, await aca.list_apps(call, caller, sub, route.group))
    group = _require_group(route)
    name = route.name
    if route.action is None:
        return await _app_item(call, caller, route, method, sub, group, name)
    if route.extra:
        raise _refuse_not_built(f"The {route.action} call of an app")
    if route.action == "listSecrets" and method == "POST":
        return Reply(200, await aca.list_secrets(call, caller, sub, group, name))
    if route.action in ("start", "stop") and method == "POST":
        if route.action == "start":
            await aca.start_app(call, caller, sub, group, name)
        else:
            await aca.stop_app(call, caller, sub, group, name)
        return Reply(200, None)
    raise _refuse_not_built(f"The {route.action} call of an app")


async def _app_item(
    call: Call, caller: Any, route: Route, method: str, sub: str, group: str, name: str
) -> Reply:
    if method == "GET":
        return Reply(200, await aca.get_app(call, caller, sub, group, name))
    if method == "PUT":
        status, payload = await aca.put_app(call, caller, sub, group, name, json_body(call))
        return Reply(status, payload)
    if method == "PATCH":
        return Reply(200, await aca.patch_app(call, caller, sub, group, name, json_body(call)))
    if method == "DELETE":
        await aca.delete_app(call, caller, sub, group, name)
        return Reply(200, None)
    raise _refuse_not_built(f"The {method} call of an app")


async def _envs(call: Call, caller: Any, route: Route, method: str) -> Reply:
    sub = route.subscription
    if route.name is None:
        if method != "GET":
            raise _refuse_not_built(f"{method} on a list of environments")
        return Reply(200, await aca.list_envs(call, caller, sub, route.group))
    group = _require_group(route)
    if route.action is not None:
        raise _refuse_not_built(f"The {route.action} call of an environment")
    name = route.name
    if method == "GET":
        return Reply(200, await aca.get_env(call, caller, sub, group, name))
    if method == "PUT":
        status, payload = await aca.put_env(call, caller, sub, group, name, json_body(call))
        return Reply(status, payload)
    if method == "PATCH":
        return Reply(200, await aca.patch_env(call, caller, sub, group, name, json_body(call)))
    if method == "DELETE":
        await aca.delete_env(call, caller, sub, group, name)
        return Reply(200, None)
    raise _refuse_not_built(f"The {method} call of an environment")


async def _groups(
    call: Call, caller: Any, route: Route, method: str, query: dict[str, list[str]]
) -> Reply:
    sub = route.subscription
    if route.name is None:
        if method != "GET":
            raise _refuse_not_built(f"{method} on a list of groups")
        return Reply(200, await aci.list_groups(call, caller, sub, route.group))
    group = _require_group(route)
    name = route.name
    if route.action is None:
        return await _group_item(call, caller, method, sub, group, name)
    if (
        route.action == "containers"
        and len(route.extra) == 2
        and route.extra[1] == "logs"
        and method == "GET"
    ):
        return Reply(200, await aci.group_logs(call, caller, sub, group, name, _tail(query)))
    if route.action in ("start", "stop", "restart") and not route.extra and method == "POST":
        if route.action == "start":
            await aci.start_group(call, caller, sub, group, name)
        elif route.action == "stop":
            await aci.stop_group(call, caller, sub, group, name)
        else:
            await aci.restart_group(call, caller, sub, group, name)
        return Reply(204, None)
    raise _refuse_not_built(f"The {route.action} call of a container group")


async def _group_item(
    call: Call, caller: Any, method: str, sub: str, group: str, name: str
) -> Reply:
    if method == "GET":
        return Reply(200, await aci.get_group(call, caller, sub, group, name))
    if method == "PUT":
        status, payload = await aci.put_group(call, caller, sub, group, name, json_body(call))
        return Reply(status, payload)
    if method == "PATCH":
        return Reply(200, await aci.patch_group(call, caller, sub, group, name, json_body(call)))
    if method == "DELETE":
        await aci.delete_group(call, caller, sub, group, name)
        return Reply(200, None)
    raise _refuse_not_built(f"The {method} call of a container group")


async def _machines(
    call: Call, caller: Any, route: Route, method: str, query: dict[str, list[str]]
) -> Reply:
    sub = route.subscription
    if route.location is not None:
        if method != "GET":
            raise _refuse_not_built(f"{method} on machines by location")
        return Reply(200, await vms.list_vms_in_location(call, caller, sub, route.location))
    if route.name is None:
        if method != "GET":
            raise _refuse_not_built(f"{method} on a list of machines")
        instance = "instanceView" in " ".join(query.get("$expand", []))
        return Reply(200, await vms.list_vms(call, caller, sub, route.group, instance))
    group = _require_group(route)
    name = route.name
    if route.action is None:
        return await _machine_item(call, caller, method, sub, group, name, query)
    if route.extra:
        raise _refuse_not_built(f"The {route.action} call of a machine")
    if route.action == "instanceView" and method == "GET":
        return Reply(200, await vms.instance_view(call, caller, sub, group, name))
    if route.action == "vmSizes" and method == "GET":
        return Reply(200, vms.sizes_json())
    return await _machine_power(call, caller, route.action, method, sub, group, name)


async def _machine_item(
    call: Call,
    caller: Any,
    method: str,
    sub: str,
    group: str,
    name: str,
    query: dict[str, list[str]],
) -> Reply:
    if method == "GET":
        instance = "instanceView" in " ".join(query.get("$expand", []))
        return Reply(200, await vms.get_vm(call, caller, sub, group, name, instance))
    if method == "PUT":
        status, payload = await vms.put_vm(call, caller, sub, group, name, json_body(call))
        return Reply(status, payload)
    if method == "PATCH":
        return Reply(200, await vms.patch_vm(call, caller, sub, group, name, json_body(call)))
    if method == "DELETE":
        await vms.delete_vm(call, caller, sub, group, name)
        return Reply(200, None)
    raise _refuse_not_built(f"The {method} call of a machine")


async def _machine_power(
    call: Call, caller: Any, action: str, method: str, sub: str, group: str, name: str
) -> Reply:
    actions = {
        "start": vms.start_vm,
        "powerOff": vms.power_off_vm,
        "deallocate": vms.deallocate_vm,
        "restart": vms.restart_vm,
    }
    if action not in actions or method != "POST":
        raise _refuse_not_built(f"The {action} call of a machine")
    await actions[action](call, caller, sub, group, name)
    return Reply(200, None)

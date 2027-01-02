"""Azure Container Registry management calls (Microsoft.ContainerRegistry, api-version 2026-11-01):
the routes and the
refusals. The calls are in azure_registry_calls.py and the bodies in azure_registry_spec.py; the
calls that need a
network or another service's login are refused here by name, with Azure's error shape.

Tasks and runs are in azure_registry_tasks.py and azure_registry_run_calls.py, and they also take
the api-version of
the 2019 SDK (their calls are not in the 2026 SDK). Their steps run on the build runner in
azure_registry_runs.py.

The server claims a path by its provider, so the other Azure parts never see these calls.
"""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote

from starlette.responses import JSONResponse, Response

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_registry_calls as calls
from app.cloud.compute import azure_registry_run_calls as runs
from app.cloud.compute import azure_registry_tasks as tasks
from app.cloud.compute.azure_containers_arm import (
    RESOURCE_GROUP,
    SUBSCRIPTION,
    arm_caller,
    check,
    json_body,
)
from app.cloud.compute.azure_containers_arm import render as arm_render
from app.cloud.compute.azure_registry_spec import API_VERSION, KIND, PROVIDER

# The api-version of the 2019 SDK, which is the one its task and run calls are written for.
TASK_VERSION = "2019-04-01"
INTERNAL = Refused("InternalError", "The call failed on this machine. Try again later.", 500)
STORE = Refused(
    "InvalidRequestContent", "A name or a value has a character this machine does not store.", 400
)
PATH = re.compile(
    r"(?:/subscriptions/(?P<sub>[^/]+))?(?:/resourceGroups/(?P<group>[^/]+))?"
    r"/providers/Microsoft\.ContainerRegistry(?P<rest>(?:/[^/]+)*)"
)
# Calls of this provider that this machine does not build. Each names why, so the refusal is a plain
# sentence.
NETWORK = "it needs a network to another registry or service, which this machine does not reach"
BUILDER = "it needs a build runner, which this machine does not run"
LOGIN = "it needs the data plane's token login, which this machine does not build"
LATER = {
    "importImage": NETWORK,
    "generateCredentials": LOGIN,
    "scopeMaps": LOGIN,
    "tokens": LOGIN,
    "webhooks": NETWORK,
    "replications": NETWORK,
    "cacheRules": NETWORK,
    "credentialSets": NETWORK,
    "connectedRegistries": NETWORK,
    "privateEndpointConnections": NETWORK,
    "privateLinkResources": NETWORK,
    "listPrivateLinkResources": NETWORK,
    "exportPipelines": NETWORK,
    "importPipelines": NETWORK,
    "pipelineRuns": NETWORK,
    "taskRuns": BUILDER,
    "agentPools": BUILDER,
    "buildSourceUploadUrl": BUILDER,
}
OPERATIONS = (
    "registries/read",
    "registries/write",
    "registries/delete",
    "registries/listCredentials/action",
    "registries/regenerateCredential/action",
    "registries/listUsages/read",
    "checkNameAvailability/read",
)


@dataclass(frozen=True)
class Route:
    subscription: str | None
    group: str | None
    rest: tuple[str, ...]


def parse(raw_path: str) -> Route | None:
    """Splits the raw path first and decodes each part after, so an encoded slash stays inside one
    name."""
    found = PATH.fullmatch(raw_path)
    if found is None:
        return None
    rest = tuple(unquote(part) for part in found.group("rest").split("/") if part)
    sub, group = found.group("sub"), found.group("group")
    return Route(unquote(sub) if sub else None, unquote(group) if group else None, rest)


def matches(raw_path: str, query: str, headers: Any) -> bool:
    return parse(raw_path) is not None


async def answer(call: Call) -> Response:
    calls.switch()
    route = parse(call.request.raw_path)
    if route is None or not route.rest:
        raise Refused(
            "InvalidResourceType", "This path is not a resource this machine serves.", 400
        )
    if runs.is_log_link(route.rest, call.request.method):
        # The link carries its own signature, so it is checked before the sign-in, as a storage link
        # is.
        return await runs.serve_log(
            call, route.subscription or "", route.group or "", route.rest[1], route.rest[3]
        )
    query = parse_qs(call.request.query)
    allowed = {API_VERSION, TASK_VERSION} if _takes_task_version(route.rest) else {API_VERSION}
    if (query.get("api-version") or [None])[0] not in allowed:
        raise Refused(
            "InvalidApiVersionParameter",
            f"The api-version must be {' or '.join(sorted(allowed))} for this service.",
            400,
        )
    if route.subscription is not None:
        check(SUBSCRIPTION, route.subscription, "subscription id")
    if route.group is not None:
        check(RESOURCE_GROUP, route.group, "resource group name")
    caller = await arm_caller(call)
    status, payload = await _dispatch(call, caller, route)
    headers = {"x-ms-request-id": call.request.request_id}
    if payload is None:
        return Response(status_code=status, headers=headers)
    return JSONResponse(payload, status_code=status, headers=headers)


def render(refused: Refused, request_id: str) -> Response:
    return arm_render(refused, request_id)


async def _dispatch(call: Call, caller: Any, route: Route) -> tuple[int, Any]:
    method = call.request.method
    rest = list(route.rest)
    if rest == ["operations"] and method == "GET":
        return 200, {"value": [_operation(name) for name in OPERATIONS]}
    if rest == ["checkNameAvailability"] and method == "POST":
        _need_sub(route)
        return 200, await calls.check_name_available(call.session, json_body(call))
    if rest == ["registries"] and method == "GET":
        _need_sub(route)
        return 200, await calls.list_(call, caller, route.subscription or "", route.group)
    if rest and rest[0] == "registries" and len(rest) >= 2:
        _need_sub(route)
        return await _registry(call, caller, route, method, rest[1:])
    if rest and rest[0] in LATER:
        raise Refused(
            "NotSupported",
            f"The {rest[0]} calls are not built on this machine: {LATER[rest[0]]}.",
            400,
        )
    raise Refused(
        "InvalidResourceType", f"The {'/'.join(rest)} calls are not served on this machine.", 400
    )


def _need_sub(route: Route) -> None:
    if route.subscription is None:
        raise Refused("InvalidResourceType", "This call needs a subscription in its path.", 400)


def _takes_task_version(rest: tuple[str, ...]) -> bool:
    """Tasks, runs and scheduleRun also take the 2019 api-version, which is the one their calls are
    written for."""
    return (
        len(rest) >= 3 and rest[0] == "registries" and rest[2] in ("tasks", "runs", "scheduleRun")
    )


async def _tasks_or_runs(
    call: Call, caller: Any, route: Route, action: str, tail: list[str], name: str
) -> tuple[int, Any]:
    sub = route.subscription or ""
    group = _group(route)
    if action == "tasks":
        return await tasks.dispatch(call, caller, sub, group, name, call.request.method, tail)
    return await runs.dispatch(call, caller, sub, group, name, call.request.method, tail)


def _group(route: Route) -> str:
    if route.group is None:
        raise Refused("InvalidResourceType", "This call needs a resource group in its path.", 400)
    return route.group


async def _registry(
    call: Call, caller: Any, route: Route, method: str, tail: list[str]
) -> tuple[int, Any]:
    sub = route.subscription or ""
    group = _group(route)
    name = tail[0]
    if len(tail) == 1:
        if method == "GET":
            return 200, await calls.get(call, caller, sub, group, name)
        if method == "PUT":
            return await calls.put(call, caller, sub, group, name, json_body(call))
        if method == "PATCH":
            return 200, await calls.patch(call, caller, sub, group, name, json_body(call))
        if method == "DELETE":
            await calls.delete(call, caller, sub, group, name)
            return 200, None
        raise Refused(
            "InvalidResourceType", f"The {method} call of a registry is not served here.", 400
        )
    action = tail[1]
    if action in ("tasks", "runs"):
        return await _tasks_or_runs(call, caller, route, action, tail[2:], name)
    if action == "scheduleRun" and method == "POST" and len(tail) == 2:
        return 200, await runs.schedule(
            call, caller, route.subscription or "", group, name, json_body(call)
        )
    if len(tail) != 2:
        raise Refused(
            "NotSupported", f"The {action} calls of a registry are not built on this machine.", 400
        )
    if action == "listCredentials" and method == "POST":
        return 200, await calls.list_credentials(call, caller, group, name)
    if action == "regenerateCredential" and method == "POST":
        return 200, await calls.regenerate(call, caller, group, name, json_body(call))
    if action == "listUsages" and method == "GET":
        return 200, await calls.usages(call, caller, group, name)
    if action in LATER:
        raise Refused(
            "NotSupported", f"The {action} call is not built on this machine: {LATER[action]}.", 400
        )
    raise Refused(
        "InvalidResourceType", f"The {action} call of a registry is not served here.", 400
    )


def _operation(name: str) -> dict[str, Any]:
    provider_op = f"{PROVIDER}/{name}"
    return {
        "name": provider_op,
        "display": {
            "provider": "Microsoft Container Registry",
            "resource": KIND,
            "operation": name,
        },
    }

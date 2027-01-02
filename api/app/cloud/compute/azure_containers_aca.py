"""Container Apps on this machine: managed environments and apps (Microsoft.App/managedEnvironments,
containerApps).

An environment here is a name with its settings: it has no network of its own. An app is one
container with one
replica, run by the shared container driver, with ingress on 127.0.0.1 only. Creating, reading,
listing, changing
tags, starting, stopping, listing its secrets and deleting are built. Other calls of the service are
refused
by the route with the cloud's code.
"""

import re
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute.azure_containers_aca_spec import clean_app, ingress_port, plan_app
from app.cloud.compute.azure_containers_arm import (
    DOCKER_SAFE,
    check,
    list_json,
    may_use,
    only_keys,
    over_limit,
    plain_string,
    refuse_unless,
    resource_id,
    tags_of,
)
from app.cloud.compute.azure_containers_run import RUNNING, STOPPED, Plan
from app.cloud.compute.azure_containers_store import (
    count_rows,
    find,
    find_environment,
    list_rows,
    seal,
    take_ports,
    unseal,
    used_ports,
)
from app.cloud.compute.settings_azure_containers import (
    AzureContainersSettings,
    azure_containers_settings,
)
from app.cloud.compute.tables_azure_containers import CloudContainerApp, CloudContainerEnvironment
from app.cloud.containers import ContainerSettings

PROVIDER = "Microsoft.App"
APP_KIND = "containerApps"
ENV_KIND = "managedEnvironments"
ENV_ID = re.compile(
    r"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.App/managedEnvironments/([^/]+)"
)
ENV_TOP_KEYS = frozenset({"location", "tags", "properties"})
ENV_PROPERTY_KEYS = frozenset({"appLogsConfiguration", "publicNetworkAccess"})
ENV_READ_ONLY = frozenset(
    {"provisioningState", "defaultDomain", "staticIp", "id", "name", "type", "systemData"}
)


def _limits() -> tuple[AzureContainersSettings, ContainerSettings]:
    return azure_containers_settings(), run.driver().settings


def revision_name(name: str, body: dict[str, Any], generation: int) -> str:
    suffix = body["properties"]["template"].get("revisionSuffix") or str(generation)
    return f"{name}--{suffix}"


def _volume_names(name: str, body: dict[str, Any]) -> list[str]:
    return [
        f"{name}-{volume['name']}" for volume in body["properties"]["template"].get("volumes", [])
    ]


def _echo_secrets(body: dict[str, Any]) -> list[dict[str, str]]:
    """Azure lists secret names only. The values come from listSecrets, as in Azure."""
    return [
        {"name": item["name"]} for item in body["properties"]["configuration"].get("secrets", [])
    ]


def app_json(row: CloudContainerApp, state: str) -> dict[str, Any]:
    body = row.body
    props = body["properties"]
    config = props["configuration"]
    running = state == RUNNING
    revision = revision_name(row.name, body, row.generation)
    ingress = config.get("ingress")
    shown_ingress = None
    if ingress is not None:
        shown_ingress = {
            **ingress,
            "fqdn": "127.0.0.1",
            "hostPort": row.host_ports.get(str(ingress["targetPort"])),
        }
    return {
        "id": resource_id(row.subscription_id, row.resource_group, PROVIDER, APP_KIND, row.name),
        "name": row.name,
        "type": f"{PROVIDER}/{APP_KIND}",
        "location": row.location,
        "tags": row.tags,
        "properties": {
            **{
                key: value
                for key, value in props.items()
                if key not in ("configuration", "template")
            },
            "provisioningState": "Succeeded",
            "runningStatus": "Running" if running else "Stopped",
            "latestRevisionName": revision,
            "latestReadyRevisionName": revision if running else "",
            "latestRevisionFqdn": "127.0.0.1" if ingress is not None else "",
            "configuration": {
                "activeRevisionsMode": "Single",
                "secrets": _echo_secrets(body),
                "ingress": shown_ingress,
            },
            "template": props["template"],
        },
    }


def env_json(row: CloudContainerEnvironment) -> dict[str, Any]:
    return {
        "id": resource_id(row.subscription_id, row.resource_group, PROVIDER, ENV_KIND, row.name),
        "name": row.name,
        "type": f"{PROVIDER}/{ENV_KIND}",
        "location": row.location,
        "tags": row.tags,
        "properties": {
            **row.body.get("properties", {}),
            "provisioningState": "Succeeded",
            "defaultDomain": "127.0.0.1",
            "staticIp": "",
            "zoneRedundant": False,
        },
    }


def _clean_env(body: dict[str, Any]) -> dict[str, Any]:
    """An environment's settings that are built here. Networks, workload profiles and Dapr are
    refused."""
    only_keys(
        body,
        ENV_TOP_KEYS | frozenset({"id", "name", "type", "systemData"}),
        "A managed environment",
    )
    props = body.get("properties") or {}
    if not isinstance(props, dict):
        raise Refused(
            "InvalidRequestContent", "The properties of an environment are an object.", 400
        )
    only_keys(props, ENV_PROPERTY_KEYS | ENV_READ_ONLY, "The properties of an environment")
    props = {key: value for key, value in props.items() if key not in ENV_READ_ONLY}
    if props.get("publicNetworkAccess", "Enabled") != "Enabled":
        raise Refused(
            "InvalidRequestContent",
            "Only publicNetworkAccess Enabled is built on this machine.",
            400,
        )
    logs = props.get("appLogsConfiguration")
    if logs is not None and (
        not isinstance(logs, dict) or logs.get("destination") not in (None, "none")
    ):
        raise Refused(
            "InvalidRequestContent",
            "Log shipping is not built on this machine: use destination none.",
            400,
        )
    return {
        "location": plain_string(body.get("location"), "The location", 64),
        "tags": tags_of(body.get("tags")),
        "properties": {key: value for key, value in props.items() if key != "publicNetworkAccess"},
    }


async def _env(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> CloudContainerEnvironment:
    row = await find_environment(call.session, subscription, group.lower(), name.lower())
    if row is None or not may_use(caller.container_prefix, row.name_key):
        raise Refused(
            "ResourceNotFound",
            f"The Resource 'Microsoft.App/managedEnvironments/{name}' under resource group "
            f"'{group}' was not found.",
            404,
        )
    return row


async def list_envs(
    call: Call, caller: Any, subscription: str, group: str | None
) -> dict[str, Any]:
    rows = await list_rows(
        call.session, CloudContainerEnvironment, subscription, group.lower() if group else None
    )
    return list_json(
        [env_json(row) for row in rows if may_use(caller.container_prefix, row.name_key)]
    )


async def get_env(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> dict[str, Any]:
    return env_json(await _env(call, caller, subscription, group, name))


async def put_env(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    settings = azure_containers_settings()
    check(DOCKER_SAFE, name, "managed environment name")
    refuse_unless(
        may_use(caller.container_prefix, name.lower()),
        "AuthorizationFailed",
        "This key may not use that environment name.",
    )
    clean = _clean_env(body)
    row = await find_environment(call.session, subscription, group.lower(), name.lower())
    if row is None:
        over_limit(
            await count_rows(call.session, CloudContainerEnvironment),
            settings.cloud_azure_containers_max_environments,
            "managed environments",
        )
        row = CloudContainerEnvironment(
            subscription_id=subscription,
            resource_group=group,
            resource_group_key=group.lower(),
            name=name,
            name_key=name.lower(),
        )
        call.session.add(row)
        status = 201
    else:
        status = 200
    row.location = clean["location"]
    row.tags = clean["tags"]
    row.body = clean
    await call.session.flush()
    return status, env_json(row)


async def patch_env(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    only_keys(body, frozenset({"tags"}), "A managed environment update")
    row = await _env(call, caller, subscription, group, name)
    row.tags = tags_of(body.get("tags"))
    await call.session.flush()
    return env_json(row)


async def delete_env(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _env(call, caller, subscription, group, name)
    env_id = resource_id(
        row.subscription_id, row.resource_group, PROVIDER, ENV_KIND, row.name
    ).lower()
    in_use = await list_rows(call.session, CloudContainerApp, None, None)
    if any(app.environment_key == env_id for app in in_use):
        raise Refused("EnvironmentInUse", "Delete the apps in this environment first.", 409)
    await call.session.delete(row)
    await call.session.flush()


async def _app(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> CloudContainerApp:
    row = await find(call.session, CloudContainerApp, subscription, group.lower(), name.lower())
    if row is None or not may_use(caller.container_prefix, row.name_key):
        raise Refused(
            "ResourceNotFound",
            f"The Resource 'Microsoft.App/containerApps/{name}' under resource group '{group}' was "
            f"not found.",
            404,
        )
    return row


async def _environment_key(call: Call, env_id: str) -> str:
    """An environment the app names must exist. Its key is the lower-case id, which is unique."""
    match = ENV_ID.fullmatch(env_id)
    if match is None:
        raise Refused(
            "InvalidRequestContent",
            "The environment id is not the id of a managed environment.",
            400,
        )
    row = await find_environment(
        call.session, match.group(1), match.group(2).lower(), match.group(3).lower()
    )
    if row is None:
        raise Refused("ResourceNotFound", "The managed environment of this app was not found.", 404)
    return env_id.lower()


def _plan(call: Call, row: CloudContainerApp) -> Plan:
    settings, limits = _limits()
    secrets = unseal(call.settings, row.secrets_box)
    return plan_app(row.name, row.body, secrets, row.host_ports, settings, limits)


async def list_apps(
    call: Call, caller: Any, subscription: str, group: str | None
) -> dict[str, Any]:
    rows = await list_rows(
        call.session, CloudContainerApp, subscription, group.lower() if group else None
    )
    items = [
        app_json(row, await run.live_state(run.driver_name(row.name)))
        for row in rows
        if may_use(caller.container_prefix, row.name_key)
    ]
    return list_json(items)


async def get_app(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> dict[str, Any]:
    row = await _app(call, caller, subscription, group, name)
    return app_json(row, await run.live_state(run.driver_name(name)))


async def put_app(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    settings, limits = _limits()
    run.require_containers()
    check(DOCKER_SAFE, name, "container app name")
    refuse_unless(
        may_use(caller.container_prefix, name.lower()),
        "AuthorizationFailed",
        "This key may not use that app name.",
    )
    clean, secrets = clean_app(body, settings)
    props = clean["properties"]
    by_id = props.pop("environmentId", None)
    by_old_name = props.pop("managedEnvironmentId", None)
    if by_id is not None and by_old_name is not None and by_id != by_old_name:
        raise Refused(
            "InvalidRequestContent", "The environment id is given twice, with two values.", 400
        )
    env_id = by_id or by_old_name
    if env_id is None:
        raise Refused(
            "InvalidRequestContent", "A container app needs the id of its managed environment.", 400
        )
    props["environmentId"] = env_id
    env_key = await _environment_key(call, env_id)
    row = await find(call.session, CloudContainerApp, subscription, group.lower(), name.lower())
    used = await used_ports(call.session)
    if row is None:
        over_limit(
            await count_rows(call.session, CloudContainerApp),
            settings.cloud_azure_containers_max_apps,
            "container apps",
        )
    else:
        used -= set(row.host_ports.values())
    host = take_ports(used, ingress_port(clean), limits)
    plan = plan_app(name, clean, secrets, host, settings, limits)
    if row is None:
        row = CloudContainerApp(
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
        await run.remove(run.driver_name(name), _volume_names(name, row.body))
        if row.body.get("properties", {}).get("template") != clean["properties"]["template"]:
            row.generation += 1
        status = 200
    row.environment_key = env_key
    row.location = clean["location"]
    row.tags = clean["tags"]
    row.body = clean
    row.secrets_box = seal(call.settings, secrets)
    row.host_ports = host
    row.driver_name = run.driver_name(name)
    row.desired = RUNNING
    await call.session.flush()
    ref = await run.bring_up(plan)
    return status, app_json(row, await run.live_state(ref))


async def patch_app(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    """A PATCH changes tags here. Any other change is sent as the whole app with PUT."""
    only_keys(body, frozenset({"tags"}), "A container app update")
    row = await _app(call, caller, subscription, group, name)
    row.tags = tags_of(body.get("tags"))
    await call.session.flush()
    return app_json(row, await run.live_state(run.driver_name(name)))


async def delete_app(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _app(call, caller, subscription, group, name)
    await run.remove(run.driver_name(name), _volume_names(name, row.body))
    await call.session.delete(row)
    await call.session.flush()


async def list_secrets(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> dict[str, Any]:
    row = await _app(call, caller, subscription, group, name)
    values = unseal(call.settings, row.secrets_box)
    return {"value": [{"name": key, "value": values[key]} for key in sorted(values)]}


async def start_app(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _app(call, caller, subscription, group, name)
    row.desired = RUNNING
    await run.bring_up(_plan(call, row))


async def stop_app(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _app(call, caller, subscription, group, name)
    row.desired = STOPPED
    await run.stop(run.driver_name(name))

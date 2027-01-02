"""Container groups of Azure Container Instances on this machine:
Microsoft.ContainerInstance/containerGroups.

Create or replace, read, list, change tags, start, stop, restart, read the logs and delete are built
here.
Each group is one container, run by the shared container driver with its own limits and host ports
on 127.0.0.1.
The route refuses the other calls of the service with the cloud's code.
"""

from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute.azure_containers_aci_spec import clean_group, container_ports, plan_group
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
from app.cloud.compute.azure_containers_run import ABSENT, RUNNING, STOPPED, Plan
from app.cloud.compute.azure_containers_store import (
    count_rows,
    find,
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
from app.cloud.compute.tables_azure_containers import CloudContainerGroup
from app.cloud.containers import ContainerSettings

PROVIDER = "Microsoft.ContainerInstance"
KIND = "containerGroups"
SECURE = "secure"
MAX_TAIL = 1000


def _limits() -> tuple[AzureContainersSettings, ContainerSettings]:
    return azure_containers_settings(), run.driver().settings


def volume_names(name: str, body: dict[str, Any]) -> list[str]:
    """The driver names of the group's volumes: its name, then each volume's name."""
    return [f"{name}-{volume['name']}" for volume in body["properties"].get("volumes") or []]


def _plan(call: Call, row: CloudContainerGroup) -> Plan:
    settings, limits = _limits()
    secrets = unseal(call.settings, row.secrets_box)
    return plan_group(row.name, row.body, secrets, row.host_ports, settings, limits)


def _state_name(state: str) -> str:
    """Azure's names for the state of a group: Running or Stopped. A state that was not read is
    Unknown."""
    return {RUNNING: "Running", STOPPED: "Stopped", ABSENT: "Stopped"}.get(state, "Unknown")


def _echo_container(cprops: dict[str, Any]) -> dict[str, Any]:
    """The container as Azure returns it: a secure variable is written but never read back."""
    echo = dict(cprops)
    echo["environmentVariables"] = [
        item for item in cprops.get("environmentVariables") or [] if not item.get(SECURE)
    ]
    return echo


def group_json(row: CloudContainerGroup, state: str) -> dict[str, Any]:
    props = row.body["properties"]
    container = props["containers"][0]
    shown = _state_name(state)
    ip = props.get("ipAddress")
    address = None
    if ip is not None:
        address = {**ip, "ip": "127.0.0.1", "hostPorts": dict(row.host_ports)}
    return {
        "id": resource_id(row.subscription_id, row.resource_group, PROVIDER, KIND, row.name),
        "name": row.name,
        "type": f"{PROVIDER}/{KIND}",
        "location": row.location,
        "tags": row.tags,
        "properties": {
            "provisioningState": "Succeeded",
            "containers": [
                {
                    "name": container["name"],
                    "properties": {
                        **_echo_container(container["properties"]),
                        "instanceView": {"currentState": {"state": shown}, "restartCount": 0},
                    },
                }
            ],
            "restartPolicy": "Never",
            "osType": "Linux",
            "sku": "Standard",
            "ipAddress": address,
            "volumes": props.get("volumes") or [],
            "instanceView": {"state": shown, "events": []},
        },
    }


async def _find(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> CloudContainerGroup:
    """A group the key may use. Another key's group is reported as not found, so names do not
    leak."""
    row = await find(call.session, CloudContainerGroup, subscription, group.lower(), name.lower())
    if row is None or not may_use(caller.container_prefix, row.name_key):
        raise Refused(
            "ResourceNotFound",
            f"The Resource 'Microsoft.ContainerInstance/containerGroups/{name}' under resource "
            f"group '{group}' was not found.",
            404,
        )
    return row


async def list_groups(
    call: Call, caller: Any, subscription: str, group: str | None
) -> dict[str, Any]:
    rows = await list_rows(
        call.session, CloudContainerGroup, subscription, group.lower() if group else None
    )
    shown = [row for row in rows if may_use(caller.container_prefix, row.name_key)]
    items = [group_json(row, await run.live_state(run.driver_name(row.name))) for row in shown]
    return list_json(items)


async def get_group(
    call: Call, caller: Any, subscription: str, group: str, name: str
) -> dict[str, Any]:
    row = await _find(call, caller, subscription, group, name)
    return group_json(row, await run.live_state(run.driver_name(name)))


async def put_group(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    """Creates the group, or replaces it: a replaced group is removed and run again with the new
    spec."""
    settings, limits = _limits()
    run.require_containers()
    check(DOCKER_SAFE, name, "container group name")
    refuse_unless(
        may_use(caller.container_prefix, name.lower()),
        "AuthorizationFailed",
        "This key may not use that container group name.",
    )
    clean, secrets = clean_group(body, settings)
    row = await find(call.session, CloudContainerGroup, subscription, group.lower(), name.lower())
    used = await used_ports(call.session)
    before: Plan | None = None
    if row is None:
        over_limit(
            await count_rows(call.session, CloudContainerGroup),
            settings.cloud_azure_containers_max_groups,
            "container groups",
        )
    else:
        used -= set(row.host_ports.values())
    host = take_ports(used, container_ports(clean), limits)
    # The spec is checked before anything is removed, so a refused body leaves the running group
    # alone.
    plan = plan_group(name, clean, secrets, host, settings, limits)
    if row is None:
        row = CloudContainerGroup(
            subscription_id=subscription,
            resource_group=group,
            resource_group_key=group.lower(),
            name=name,
            name_key=name.lower(),
        )
        call.session.add(row)
        status = 201
    else:
        # The running container is kept as a plan, so that it can run again if the new spec cannot.
        if await run.live_state(run.driver_name(name)) == RUNNING:
            before = _plan(call, row)
        await run.remove(run.driver_name(name), volume_names(name, row.body))
        status = 200
    row.location = clean["location"]
    row.tags = clean["tags"]
    row.body = clean
    row.secrets_box = seal(call.settings, secrets)
    row.host_ports = host
    row.driver_name = run.driver_name(name)
    row.desired = "Running"
    await call.session.flush()
    try:
        ref = await run.bring_up(plan)
    except Refused:
        if before is not None:
            await run.bring_up(before)
        raise
    return status, group_json(row, await run.live_state(ref))


async def patch_group(
    call: Call, caller: Any, subscription: str, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Only tags change after a group is made. Its container is not changed in place, as Azure does
    not either."""
    only_keys(body, frozenset({"tags"}), "A container group update")
    row = await _find(call, caller, subscription, group, name)
    row.tags = tags_of(body.get("tags"))
    await call.session.flush()
    return group_json(row, await run.live_state(run.driver_name(name)))


async def delete_group(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    await run.remove(run.driver_name(name), volume_names(name, row.body))
    await call.session.delete(row)
    await call.session.flush()


async def start_group(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = "Running"
    await run.bring_up(_plan(call, row))


async def stop_group(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    row = await _find(call, caller, subscription, group, name)
    row.desired = "Stopped"
    await run.stop(run.driver_name(name))


async def restart_group(call: Call, caller: Any, subscription: str, group: str, name: str) -> None:
    """Removes the container and runs it again from its stored spec. Its writable layer is new."""
    row = await _find(call, caller, subscription, group, name)
    row.desired = "Running"
    await run.remove(run.driver_name(name), [])
    await run.bring_up(_plan(call, row))


async def group_logs(
    call: Call, caller: Any, subscription: str, group: str, name: str, tail: int
) -> dict[str, str]:
    await _find(call, caller, subscription, group, name)
    run.require_containers()
    text = await run.driver_call(
        run.driver().logs(run.driver_name(name), tail=min(max(tail, 1), MAX_TAIL))
    )
    return {"content": text}

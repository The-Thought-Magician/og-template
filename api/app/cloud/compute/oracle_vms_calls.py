"""The calls on OCI Compute instances and shapes: launch, read, list, update, terminate, the power
actions and the
shape list. Each handler checks its own rules and raises Oracle's refusal with one plain sentence.

Every change finishes in the caller's transaction. A power action answers with the instance, in the
state it reached.
"""

from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.compute import oracle_vms_run as run
from app.cloud.compute.amazon_containers_common import current_driver
from app.cloud.compute.oracle_vms_spec import (
    SHAPES,
    Launch,
    clean_launch,
    clean_tags,
    driver_name,
    image_of,
    shape_json,
    spec_of,
)
from app.cloud.compute.settings_oracle_vms import OracleVmsSettings
from app.cloud.compute.tables_oracle_vms import CloudOciInstance
from app.cloud.topics import oracle_shape as sh
from app.cloud.topics.oracle_shape import Req

_SETTINGS: OracleVmsSettings | None = None
PROVISIONING = "PROVISIONING"
RUNNING = "RUNNING"
STOPPED = "STOPPED"
TERMINATED = "TERMINATED"
# The actions this machine performs, and whether each one waits for the grace time (the soft ones
# do).
ACTIONS = frozenset({"START", "STOP", "RESET", "SOFTSTOP", "SOFTRESET"})
LATER_ACTIONS = {
    "DIAGNOSTICREBOOT": "Diagnostic reboots",
    "REBOOTMIGRATE": "Migrating an instance between hosts",
    "SENDDIAGNOSTICINTERRUPT": "Diagnostic interrupts",
}
WRONG_STATE = "The instance is not in a state that allows this action."
MAX_SHAPE_PAGE = 100


def settings() -> OracleVmsSettings:
    """The service's settings, read once. A test sets its own with `use_settings`."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = OracleVmsSettings()
    return _SETTINGS


def use_settings(value: OracleVmsSettings | None) -> None:
    global _SETTINGS
    _SETTINGS = value


def may(req: Req, name: str) -> bool:
    """A key may use the instances whose display name starts with its prefix. No prefix, no
    instances."""
    prefix = req.caller.vm_prefix
    return prefix is not None and name.startswith(prefix)


async def _row(req: Req, ocid: str) -> CloudOciInstance:
    row = await req.session.get(CloudOciInstance, ocid)
    if row is None or row.scope != req.scope or not may(req, row.display_name):
        raise sh.not_found()
    return row


async def _lifecycle(row: CloudOciInstance) -> str:
    """The state the instance shows: the box's state when the driver is on, else the state as last
    set."""
    if row.lifecycle_state in (TERMINATED, PROVISIONING):
        return row.lifecycle_state
    live = await run.state(row.driver_name) if row.driver_name else run.ABSENT
    if live is None:
        return row.lifecycle_state
    return RUNNING if live == run.RUNNING else STOPPED


def instance_json(row: CloudOciInstance, lifecycle: str) -> dict[str, Any]:
    config = row.config
    return {
        "id": row.id,
        "compartmentId": row.compartment_id,
        "displayName": row.display_name,
        "availabilityDomain": row.availability_domain,
        "faultDomain": config.get("faultDomain", ""),
        "region": "local",
        "shape": row.shape,
        "shapeConfig": {
            **config.get("shapeConfig", {}),
            "processorDescription": SHAPES[row.shape]["processor"],
        },
        "imageId": row.image_id,
        "sourceDetails": {
            "sourceType": "image",
            "imageId": row.image_id,
            "bootVolumeSizeInGBs": config.get("bootVolumeMb", 0) // 1024,
        },
        "hostnameLabel": config.get("hostnameLabel", ""),
        "lifecycleState": lifecycle,
        "timeCreated": row.time_created.isoformat() if row.time_created else "",
        "freeformTags": row.freeform_tags,
        "definedTags": row.defined_tags,
        "metadata": row.metadata_,
        "launchMode": "NATIVE",
    }


async def _view(req: Req, row: CloudOciInstance) -> Response:
    return sh.reply(req, 200, instance_json(row, await _lifecycle(row)))


def launch_from_row(row: CloudOciInstance) -> Launch:
    """The stored launch of an instance again, so a start can make its box anew when the driver has
    none."""
    config = row.config
    cfg = settings()
    cpus = int(config["shapeConfig"]["ocpus"])
    memory_mb = int(config["shapeConfig"]["memoryInGBs"]) * 1024
    return Launch(
        config=config,
        image=image_of(row.image_id, cfg),
        cpus=cpus,
        memory_mb=memory_mb,
        disk_mb=int(config.get("bootVolumeMb", cfg.oracle_vms_disk_mb)),
    )


async def _make_box(req: Req, row: CloudOciInstance, launch: Launch) -> None:
    spec = spec_of(driver_name(row.id), launch, current_driver().settings)
    row.driver_name = spec.name
    await run.make(spec)
    row.lifecycle_state = RUNNING


async def launch(req: Req) -> Response:
    """Launches an instance and starts its box, as OCI does. The row is kept only when the box
    starts."""
    run.require_box()
    cfg = settings()
    checked = clean_launch(req.body, cfg)
    compartment = req.body["compartmentId"]
    name = req.body["displayName"]
    if not may(req, name):
        raise sh.not_found()
    live_rows = (
        select(func.count())
        .select_from(CloudOciInstance)
        .where(CloudOciInstance.lifecycle_state != TERMINATED)
    )
    count = await req.session.scalar(live_rows)
    if int(count or 0) >= cfg.oracle_vms_max:
        raise Refused(
            "LimitExceeded",
            f"This machine already has {cfg.oracle_vms_max} instances, the most allowed.",
            400,
        )
    freeform, defined = clean_tags(req.body)
    row = CloudOciInstance(
        id=sh.new_id("instance"),
        scope=req.scope,
        display_name=name,
        compartment_id=compartment,
        availability_domain=sh.text_of(req.body, "availabilityDomain") or "",
        shape=req.body["shape"],
        image_id=req.body["imageId"],
        config=checked.config,
        freeform_tags=freeform,
        defined_tags=defined,
        metadata_=checked.config["metadata"],
        lifecycle_state=PROVISIONING,
    )
    req.session.add(row)
    await req.session.flush()
    await _make_box(req, row, checked)
    await req.session.flush()
    return await _view(req, row)


async def get(req: Req, ocid: str) -> Response:
    return await _view(req, await _row(req, ocid))


async def list_(req: Req) -> Response:
    compartment = req.query.get("compartmentId")
    if not compartment:
        raise sh.invalid("compartmentId is required to list instances.")
    sh.refuse_sorting(req)
    query = select(CloudOciInstance).where(
        CloudOciInstance.scope == req.scope, CloudOciInstance.compartment_id == compartment
    )
    if "displayName" in req.query:
        query = query.where(CloudOciInstance.display_name == req.query["displayName"])
    if "lifecycleState" in req.query:
        query = query.where(CloudOciInstance.lifecycle_state == req.query["lifecycleState"])
    rows = [
        row
        for row in await req.session.scalars(query.order_by(CloudOciInstance.id))
        if may(req, row.display_name)
    ]
    after = sh.after_of(req)
    rows = [row for row in rows if not after or row.id > after]
    shown, headers = sh.page(rows, lambda row: row.id, sh.limit_of(req))
    items = [instance_json(row, await _lifecycle(row)) for row in shown]
    return sh.reply(req, 200, items, headers)


async def update(req: Req, ocid: str) -> Response:
    """Changes the name, the tags and the metadata. A shape change or a new image needs hardware, so
    it is refused."""
    row = await _row(req, ocid)
    body = req.body
    for key in body:
        if key not in (
            "displayName",
            "freeformTags",
            "definedTags",
            "metadata",
            "shapeConfig",
            "imageId",
            "hostnameLabel",
        ):
            raise sh.invalid(f'The field "{str(key)[:40]}" is not built on this machine.')
    if "imageId" in body or (
        "shapeConfig" in body and body["shapeConfig"] != row.config.get("shapeConfig")
    ):
        raise sh.unsupported("Changing the shape or the image of an instance")
    if "displayName" in body:
        if not isinstance(body["displayName"], str) or not may(req, body["displayName"]):
            raise sh.not_found()
        row.display_name = body["displayName"]
    if "freeformTags" in body or "definedTags" in body:
        freeform, defined = clean_tags(body)
        row.freeform_tags, row.defined_tags = freeform, defined
    if "metadata" in body:
        row.metadata_ = sh.dict_of(body, "metadata")
    await req.session.flush()
    return await _view(req, row)


async def terminate(req: Req, ocid: str) -> Response:
    row = await _row(req, ocid)
    if row.lifecycle_state == TERMINATED:
        raise Refused("IncorrectState", WRONG_STATE, 409)
    if row.driver_name:
        await run.remove(row.driver_name)
    row.lifecycle_state = TERMINATED
    await req.session.flush()
    return sh.reply(req, 204)


async def action(req: Req, ocid: str, name: str) -> Response:
    """The power actions. START needs a stopped instance; STOP and RESET kill at once, the soft ones
    wait for the grace."""
    if name in LATER_ACTIONS:
        raise sh.unsupported(LATER_ACTIONS[name])
    if name not in ACTIONS:
        raise sh.invalid(
            f"The action {name[:40]} is not one of START, STOP, RESET, SOFTSTOP or SOFTRESET."
        )
    run.require_box()
    row = await _row(req, ocid)
    cfg = settings()
    grace = cfg.oracle_vms_grace_s if name.startswith("SOFT") else 0
    state = await _lifecycle(row)
    if name == "START":
        if state != STOPPED:
            raise Refused("IncorrectState", WRONG_STATE, 409)
        await _start(req, row)
    elif name in ("STOP", "SOFTSTOP"):
        if state != RUNNING:
            raise Refused("IncorrectState", WRONG_STATE, 409)
        await run.stop(row.driver_name or "", grace)
        row.lifecycle_state = STOPPED
    else:
        if state != RUNNING:
            raise Refused("IncorrectState", WRONG_STATE, 409)
        await run.stop(row.driver_name or "", grace)
        await _start(req, row)
    await req.session.flush()
    return await _view(req, row)


async def _start(req: Req, row: CloudOciInstance) -> None:
    """Starts the stored box, or makes it again from the stored launch when the driver has no box
    for it."""
    live = await run.state(row.driver_name) if row.driver_name else run.ABSENT
    if live == run.STOPPED:
        await run.start(row.driver_name or "")
        row.lifecycle_state = RUNNING
    else:
        await _make_box(req, row, launch_from_row(row))


async def list_shapes(req: Req) -> Response:
    """The flexible shapes this machine builds, in name order. The filters name no others, so they
    are not applied."""
    items = [shape_json(name) for name in sorted(SHAPES)]
    shown, headers = sh.page(items, lambda item: item["shape"], sh.limit_of(req, MAX_SHAPE_PAGE))
    return sh.reply(req, 200, shown, headers)

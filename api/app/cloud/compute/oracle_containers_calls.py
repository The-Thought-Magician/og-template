"""The calls on a container instance: create, read, list, update, move, delete, start, stop and
restart.

Each change leaves one finished work request, whose id is in the `opc-work-request-id` header of the
answer, as the cloud does. The box is made and started inside the call, so a create is already done
when it answers; its work request says whether it worked.
"""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy.sql.elements import ColumnElement
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.compute import oracle_containers_run as run
from app.cloud.compute import oracle_containers_views as view
from app.cloud.compute.oracle_containers_common import (
    WRONG_STATE,
    check_box,
    check_enabled,
    container_id,
    instance_id,
    may,
    settings,
    work_id,
)
from app.cloud.compute.oracle_containers_parse import create_plan, update_changes
from app.cloud.compute.oracle_containers_store import (
    finish_work,
    instance_of,
    list_instances,
    live_count,
    new_work,
    replay_of,
)
from app.cloud.compute.tables_oracle_containers import (
    CloudOciContainerInstance,
    CloudOciWorkRequest,
)
from app.cloud.containers import ContainerError, ContainerRefused
from app.cloud.topics.oracle_shape import (
    Req,
    invalid,
    not_found,
    precondition,
    refuse_sorting,
    reply,
    text_of,
)

STATES = frozenset({"CREATING", "UPDATING", "ACTIVE", "INACTIVE", "DELETING", "DELETED", "FAILED"})
# A retry token is at most this long, as the cloud sends it.
MAX_TOKEN = 256


def _accepted(req: Req, work: str, body: dict[str, Any] | None = None) -> Response:
    """The answer of a change: 202, with the id of its work request in the header."""
    return reply(req, 202, body, {"opc-work-request-id": work})


async def _job(
    req: Req, row: CloudOciContainerInstance, operation: str, action: str
) -> CloudOciWorkRequest:
    return new_work(
        req,
        operation,
        row.display_name,
        row.compartment_id,
        "containerInstance",
        action,
        row.id,
        work_id(),
    )


def _must_be(row: CloudOciContainerInstance, states: tuple[str, ...], what: str) -> None:
    if row.lifecycle_state not in states:
        raise Refused(
            WRONG_STATE,
            f"The instance is {row.lifecycle_state}: {what} needs it to be {' or '.join(states)}.",
            409,
        )


async def create_container_instance(req: Req) -> Response:
    box = check_box()
    who = req.caller
    token = req.call.request.headers.get("opc-retry-token")
    if token is not None:
        if not token or len(token) > MAX_TOKEN:
            raise invalid("opc-retry-token must be from 1 to 256 characters.")
        replayed = await replay_of(req, token)
        if replayed is not None:
            return _accepted(req, replayed.create_work, view.instance(replayed))
    if who.container_prefix is None:
        raise not_found()
    if await live_count(req) >= settings().oracle_containers_max_instances:
        raise Refused(
            "LimitExceeded",
            "This machine keeps no more container instances: delete one first.",
            400,
        )
    plan = create_plan(
        req.body, f"{who.container_prefix}{secrets.token_hex(4)}", box.settings, settings()
    )
    if not may(who, plan.display_name):
        raise invalid("The display name must start with the prefix of this key.")
    row = CloudOciContainerInstance(
        id=instance_id(),
        container_id=container_id(),
        scope=req.scope,
        display_name=plan.display_name,
        compartment_id=plan.compartment_id,
        availability_domain=plan.availability_domain,
        shape=plan.shape,
        config=plan.config,
        container=plan.container,
        volumes=plan.volumes,
        freeform_tags=plan.freeform_tags,
        defined_tags=plan.defined_tags,
        lifecycle_state="CREATING",
        lifecycle_details="",
        driver_ref=None,
        create_work=work_id(),
        retry_token=token,
        retry_at=req.now if token is not None else None,
        created_at=req.now,
        updated_at=req.now,
    )
    req.session.add(row)
    job = new_work(
        req,
        "CREATE_CONTAINER_INSTANCE",
        row.display_name,
        row.compartment_id,
        "containerInstance",
        "CREATED",
        row.id,
        row.create_work,
    )
    await req.session.flush()
    try:
        row.driver_ref = await run.make(box, row, settings())
    except ContainerRefused as refused:
        raise Refused("InvalidParameter", refused.message, 400) from None
    except ContainerError as error:
        row.lifecycle_state = "FAILED"
        row.lifecycle_details = error.message
        finish_work(job, req.now, error.message)
    else:
        row.lifecycle_state = "ACTIVE"
        finish_work(job, req.now, None)
    row.updated_at = req.now
    return _accepted(req, job.id, view.instance(row))


async def get_container_instance(req: Req) -> Response:
    row = await instance_of(req, req.args["containerInstanceId"])
    return reply(req, 200, view.instance(row))


async def list_container_instances(req: Req) -> Response:
    refuse_sorting(req)
    if "compartmentId" not in req.query:
        raise invalid("compartmentId is required.")
    filters: list[ColumnElement[bool]] = [
        CloudOciContainerInstance.compartment_id == req.query["compartmentId"]
    ]
    if "lifecycleState" in req.query:
        state = req.query["lifecycleState"]
        if state not in STATES:
            raise invalid("lifecycleState is not a state of a container instance.")
        filters.append(CloudOciContainerInstance.lifecycle_state == state)
    if "displayName" in req.query:
        filters.append(CloudOciContainerInstance.display_name == req.query["displayName"])
    if "availabilityDomain" in req.query:
        filters.append(
            CloudOciContainerInstance.availability_domain == req.query["availabilityDomain"]
        )
    rows, headers = await list_instances(req, filters)
    return reply(req, 200, {"items": [view.instance_summary(row) for row in rows]}, headers)


async def update_container_instance(req: Req) -> Response:
    precondition(req)
    row = await instance_of(req, req.args["containerInstanceId"])
    if row.lifecycle_state == "DELETED":
        raise Refused(WRONG_STATE, "The instance is deleted, so it cannot change.", 409)
    changes = update_changes(req.body)
    if "display_name" in changes and not may(req.caller, changes["display_name"]):
        raise invalid("The display name must start with the prefix of this key.")
    for name, value in changes.items():
        setattr(row, name, value)
    row.updated_at = req.now
    job = await _job(req, row, "UPDATE_CONTAINER_INSTANCE", "UPDATED")
    finish_work(job, req.now, None)
    return _accepted(req, job.id, view.instance(row))


async def change_container_instance_compartment(req: Req) -> Response:
    precondition(req)
    row = await instance_of(req, req.args["containerInstanceId"])
    if row.lifecycle_state == "DELETED":
        raise Refused(WRONG_STATE, "The instance is deleted, so it cannot move.", 409)
    target = text_of(req.body, "compartmentId", required=True) or ""
    row.compartment_id = target
    row.updated_at = req.now
    job = await _job(req, row, "MOVE_CONTAINER_INSTANCE", "UPDATED")
    finish_work(job, req.now, None)
    return _accepted(req, job.id)


async def delete_container_instance(req: Req) -> Response:
    precondition(req)
    row = await instance_of(req, req.args["containerInstanceId"])
    if row.lifecycle_state in ("DELETING", "DELETED"):
        raise Refused(WRONG_STATE, "The instance is already deleted or being deleted.", 409)
    if row.driver_ref or row.volumes:
        box = check_box()
        error = await run.remove(box, row)
    else:
        check_enabled()
        error = None
    job = await _job(req, row, "DELETE_CONTAINER_INSTANCE", "DELETED")
    row.updated_at = req.now
    if error is None:
        row.lifecycle_state = "DELETED"
        row.lifecycle_details = ""
        row.driver_ref = None
        row.volumes = []
        row.time_terminated = req.now
        finish_work(job, req.now, None)
    else:
        row.lifecycle_state = "FAILED"
        row.lifecycle_details = error
        finish_work(job, req.now, error)
    return _accepted(req, job.id)


async def start_container_instance(req: Req) -> Response:
    precondition(req)
    box = check_box()
    row = await instance_of(req, req.args["containerInstanceId"])
    _must_be(row, ("INACTIVE",), "starting")
    job = await _job(req, row, "START_CONTAINER_INSTANCE", "UPDATED")
    error = await run.start(box, row)
    row.lifecycle_state = "FAILED" if error else "ACTIVE"
    row.lifecycle_details = error or ""
    row.updated_at = req.now
    finish_work(job, req.now, error)
    return _accepted(req, job.id)


async def stop_container_instance(req: Req) -> Response:
    precondition(req)
    box = check_box()
    row = await instance_of(req, req.args["containerInstanceId"])
    _must_be(row, ("ACTIVE",), "stopping")
    job = await _job(req, row, "STOP_CONTAINER_INSTANCE", "UPDATED")
    error = await run.stop(box, row, int(row.config["gracefulShutdownTimeoutInSeconds"]))
    row.lifecycle_state = "FAILED" if error else "INACTIVE"
    row.lifecycle_details = error or ""
    row.updated_at = req.now
    finish_work(job, req.now, error)
    return _accepted(req, job.id)


async def restart_container_instance(req: Req) -> Response:
    precondition(req)
    box = check_box()
    row = await instance_of(req, req.args["containerInstanceId"])
    _must_be(row, ("ACTIVE",), "restarting")
    job = await _job(req, row, "RESTART_CONTAINER_INSTANCE", "UPDATED")
    error = await run.stop(box, row, int(row.config["gracefulShutdownTimeoutInSeconds"]))
    if error is None:
        error = await run.start(box, row)
    row.lifecycle_state = "FAILED" if error else "ACTIVE"
    row.lifecycle_details = error or ""
    row.updated_at = req.now
    finish_work(job, req.now, error)
    return _accepted(req, job.id)

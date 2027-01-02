"""The calls on a container (the one box of an instance), the logs of a box, and the shapes.

A container has the same id family as its instance, but its own id, name and details. Its update
changes the container's display name and tags only, as the cloud's does.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.sql.elements import ColumnElement
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.compute import oracle_containers_views as view
from app.cloud.compute.oracle_containers_common import (
    WRONG_STATE,
    check_box,
    check_enabled,
    driver,
    work_id,
)
from app.cloud.compute.oracle_containers_parse import update_changes
from app.cloud.compute.oracle_containers_store import (
    container_of,
    finish_work,
    list_instances,
    new_work,
)
from app.cloud.compute.tables_oracle_containers import (
    CloudOciContainerInstance,
    CloudOciWorkRequest,
)
from app.cloud.containers import ContainerError
from app.cloud.topics.oracle_shape import (
    Req,
    invalid,
    not_found,
    precondition,
    refuse_sorting,
    reply,
)

# The most log lines a read returns, the driver's own cap.
LOG_LINES = 1000
STATES = frozenset({"CREATING", "UPDATING", "ACTIVE", "INACTIVE", "DELETING", "DELETED", "FAILED"})


async def get_container(req: Req) -> Response:
    row = await container_of(req, req.args["containerId"])
    return reply(req, 200, view.container(row))


async def list_containers(req: Req) -> Response:
    refuse_sorting(req)
    if "compartmentId" not in req.query:
        raise invalid("compartmentId is required.")
    filters: list[ColumnElement[bool]] = [
        CloudOciContainerInstance.compartment_id == req.query["compartmentId"]
    ]
    if "lifecycleState" in req.query:
        state = req.query["lifecycleState"]
        if state not in STATES:
            raise invalid("lifecycleState is not a state of a container.")
        filters.append(CloudOciContainerInstance.lifecycle_state == state)
    if "displayName" in req.query:
        filters.append(CloudOciContainerInstance.display_name == req.query["displayName"])
    if "containerInstanceId" in req.query:
        filters.append(CloudOciContainerInstance.id == req.query["containerInstanceId"])
    if "availabilityDomain" in req.query:
        filters.append(
            CloudOciContainerInstance.availability_domain == req.query["availabilityDomain"]
        )
    rows, headers = await list_instances(req, filters)
    return reply(req, 200, {"items": [view.container_summary(row) for row in rows]}, headers)


async def update_container(req: Req) -> Response:
    precondition(req)
    row = await container_of(req, req.args["containerId"])
    if row.lifecycle_state == "DELETED":
        raise Refused(WRONG_STATE, "The container is deleted, so it cannot change.", 409)
    changes = update_changes(req.body)
    values = dict(row.container)
    if "display_name" in changes:
        values["displayName"] = changes["display_name"]
    if "freeform_tags" in changes:
        values["freeformTags"] = changes["freeform_tags"]
    if "defined_tags" in changes:
        values["definedTags"] = changes["defined_tags"]
    row.container = values
    row.updated_at = req.now
    job: CloudOciWorkRequest = new_work(
        req,
        "UPDATE_CONTAINER",
        row.display_name,
        row.compartment_id,
        "container",
        "UPDATED",
        row.container_id,
        work_id(),
    )
    finish_work(job, req.now, None)
    return reply(req, 202, view.container(row), {"opc-work-request-id": job.id})


async def retrieve_logs(req: Req) -> Response:
    """The last lines of the box's output, as plain text. The logs of an earlier run are not
    kept."""
    row = await container_of(req, req.args["containerId"])
    previous = req.query.get("isPrevious", "false")
    if previous not in ("true", "false"):
        raise invalid("isPrevious must be true or false.")
    if previous == "true":
        raise invalid("The logs of an earlier run are not kept on this machine.")
    if row.lifecycle_state == "DELETED":
        raise not_found()
    if not row.driver_ref:
        text = ""
    else:
        box = check_box()
        try:
            text = await box.logs(row.driver_ref, tail=LOG_LINES)
        except ContainerError as error:
            raise Refused("InvalidParameter", error.message, 400) from None
    return Response(
        text,
        200,
        headers={"opc-request-id": req.call.request.request_id},
        media_type="text/plain",
    )


async def list_container_instance_shapes(req: Req) -> Response:
    """The one shape. Its availability domain filter matches it, as it is offered in every
    domain."""
    refuse_sorting(req)
    if "compartmentId" not in req.query:
        raise invalid("compartmentId is required.")
    check_enabled()
    body: dict[str, Any] = {"items": [view.shape(driver().settings)]}
    return reply(req, 200, body)

"""Amazon ECS on this machine: clusters, task definitions, tasks and services, in ECS's own JSON
shape.

A call is a JSON post to `/` with `X-Amz-Target: AmazonEC2ContainerServiceV20141113.<Operation>`.
Containers run through the shared container driver (app/cloud/containers), which is off until
CLOUD_RUN_CONTAINERS is true. Operations that ECS has and this machine does not are refused by name
(amazon_containers_refused.py); an operation ECS does not have is an UnknownOperationException.

The operations are in amazon_containers_clusters.py, _defs.py, _tasks.py, _services.py and _tags.py.
EC2's virtual machines are in amazon_containers_ec2.py.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute.amazon_containers_clusters import (
    create_cluster,
    delete_cluster,
    describe_clusters,
    list_clusters,
)
from app.cloud.compute.amazon_containers_common import Ask, Body, current_driver, refuse_fields
from app.cloud.compute.amazon_containers_defs import (
    delete_task_definitions,
    deregister_task_definition,
    describe_task_definition,
    list_task_definition_families,
    list_task_definitions,
    register_task_definition,
)
from app.cloud.compute.amazon_containers_ecs_names import ECS_OPERATIONS
from app.cloud.compute.amazon_containers_refused import refusal
from app.cloud.compute.amazon_containers_services import (
    create_service,
    delete_service,
    describe_services,
    list_services,
    update_service,
)
from app.cloud.compute.amazon_containers_tags import (
    list_tags_for_resource,
    tag_resource,
    untag_resource,
)
from app.cloud.compute.amazon_containers_tasks import (
    describe_tasks,
    list_tasks,
    run_task,
    stop_task,
)

TARGET = "AmazonEC2ContainerServiceV20141113."
JSON_TYPE = "application/x-amz-json-1.1"
INTERNAL = Refused("ServerException", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameterException", "A value holds a character that cannot be stored.")
Handler = Callable[[Ask], Awaitable[Body]]

# The top-level fields each operation serves. A field not in its list is refused before the handler
# runs.
# Operations whose fields are checked in their own module (RegisterTaskDefinition, RunTask, the
# services) are not here.
FIELDS: dict[str, frozenset[str]] = {
    "CreateCluster": frozenset(
        {
            "clusterName",
            "tags",
            "settings",
            "configuration",
            "capacityProviders",
            "defaultCapacityProviderStrategy",
            "serviceConnectDefaults",
        }
    ),
    "DeleteCluster": frozenset({"cluster"}),
    "DescribeClusters": frozenset({"clusters", "include"}),
    "ListClusters": frozenset({"nextToken", "maxResults"}),
    "DescribeTaskDefinition": frozenset({"taskDefinition", "include"}),
    "DeregisterTaskDefinition": frozenset({"taskDefinition"}),
    "ListTaskDefinitions": frozenset({"familyPrefix", "status", "sort", "nextToken", "maxResults"}),
    "ListTaskDefinitionFamilies": frozenset({"familyPrefix", "status", "nextToken", "maxResults"}),
    "DeleteTaskDefinitions": frozenset({"taskDefinitions"}),
    "StopTask": frozenset({"cluster", "task", "reason"}),
    "DescribeTasks": frozenset({"cluster", "tasks", "include"}),
    "DescribeServices": frozenset({"cluster", "services", "include"}),
    "ListServices": frozenset(
        {
            "cluster",
            "nextToken",
            "maxResults",
            "launchType",
            "schedulingStrategy",
            "resourceManagementType",
        }
    ),
    "TagResource": frozenset({"resourceArn", "tags"}),
    "UntagResource": frozenset({"resourceArn", "tagKeys"}),
    "ListTagsForResource": frozenset({"resourceArn"}),
}

OPERATIONS: dict[str, Handler] = {
    "CreateCluster": create_cluster,
    "DeleteCluster": delete_cluster,
    "DescribeClusters": describe_clusters,
    "ListClusters": list_clusters,
    "RegisterTaskDefinition": register_task_definition,
    "DescribeTaskDefinition": describe_task_definition,
    "DeregisterTaskDefinition": deregister_task_definition,
    "ListTaskDefinitions": list_task_definitions,
    "ListTaskDefinitionFamilies": list_task_definition_families,
    "DeleteTaskDefinitions": delete_task_definitions,
    "RunTask": run_task,
    "StopTask": stop_task,
    "DescribeTasks": describe_tasks,
    "ListTasks": list_tasks,
    "CreateService": create_service,
    "DescribeServices": describe_services,
    "UpdateService": update_service,
    "DeleteService": delete_service,
    "ListServices": list_services,
    "TagResource": tag_resource,
    "UntagResource": untag_resource,
    "ListTagsForResource": list_tags_for_resource,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path == "/" and headers.get("x-amz-target", "").startswith(TARGET)


def _params(body: bytes) -> dict[str, Any]:
    if not body.strip():
        return {}
    try:
        data: object = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused("SerializationException", "The request body is not a JSON object.")
    return data


async def answer(call: Call) -> Response:
    caller = await auth.amazon_caller(call, "ecs")
    operation = call.request.headers.get("x-amz-target", "")[len(TARGET) :]
    if operation not in ECS_OPERATIONS:
        raise Refused("UnknownOperationException", "This ECS operation does not exist.")
    handler = OPERATIONS.get(operation)
    if handler is None:
        raise refusal(operation)
    params = _params(call.request.body)
    if operation in FIELDS:
        refuse_fields(params, FIELDS[operation])
    body = await handler(Ask(call, caller, params, current_driver()))
    headers = {"x-amzn-requestid": call.request.request_id}
    return Response(json.dumps(body), 200, headers=headers, media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    body = {"__type": refused.code, "message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(json.dumps(body), refused.status, headers=headers, media_type=JSON_TYPE)

"""Amazon's Secrets Manager calls: `X-Amz-Target: secretsmanager.<Operation>`, JSON protocol.

The operations are in aws_secrets.py (the secrets) and aws_values.py (values and their labels).
Parts that need a service this server does not have are refused here, in Amazon's error shape.
"""

import json
from collections.abc import Awaitable, Callable, Mapping

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.secrets import aws_secrets, aws_values
from app.cloud.secrets.aws_common import (
    Ask,
    Body,
    Params,
    reject_policies,
    reject_replicas,
    reject_rotation,
    reject_sharing,
)

TARGET = "secretsmanager."
JSON_TYPE = "application/x-amz-json-1.1"
INTERNAL = Refused("InternalServiceError", "An error occurred on the server side.", 500)
STORE = Refused("InvalidParameterException", "A value holds a character that cannot be stored.")
Handler = Callable[[Ask], Awaitable[Body]]

OPERATIONS: dict[str, Handler] = {
    "CreateSecret": aws_secrets.create_secret,
    "DescribeSecret": aws_secrets.describe_secret,
    "UpdateSecret": aws_secrets.update_secret,
    "DeleteSecret": aws_secrets.delete_secret,
    "RestoreSecret": aws_secrets.restore_secret,
    "ListSecrets": aws_secrets.list_secrets,
    "BatchGetSecretValue": aws_secrets.batch_get_secret_value,
    "TagResource": aws_secrets.tag_resource,
    "UntagResource": aws_secrets.untag_resource,
    "GetSecretValue": aws_values.get_secret_value,
    "PutSecretValue": aws_values.put_secret_value,
    "UpdateSecretVersionStage": aws_values.update_version_stage,
    "ListSecretVersionIds": aws_values.list_secret_version_ids,
    "GetRandomPassword": aws_values.get_random_password,
}

# Operations this server refuses whatever the call holds, with the reason in a plain sentence.
REFUSED: dict[str, str] = {
    "ReplicateSecretToRegions": reject_replicas(),
    "RemoveRegionsFromReplication": reject_replicas(),
    "StopReplicationToReplica": reject_replicas(),
    "AssociateCrossAccountReplica": reject_sharing(),
    "DisassociateCrossAccountReplica": reject_sharing(),
    "PutResourcePolicy": reject_policies(),
    "GetResourcePolicy": reject_policies(),
    "DeleteResourcePolicy": reject_policies(),
    "ListResourcePolicies": reject_policies(),
    "ValidateResourcePolicy": reject_policies(),
    "RotateSecret": reject_rotation(),
    "CancelRotateSecret": reject_rotation(),
}


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    return headers.get("x-amz-target", "").startswith(TARGET)


def _params(body: bytes) -> Params:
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
    caller = await auth.amazon_caller(call)
    operation = call.request.headers.get("x-amz-target", "")[len(TARGET) :]
    if operation in REFUSED:
        raise Refused("InvalidRequestException", REFUSED[operation])
    handler = OPERATIONS.get(operation)
    if handler is None:
        raise Refused("InvalidAction", "This Secrets Manager operation does not exist.")
    body = await handler(Ask(call, caller, _params(call.request.body)))
    headers = {"x-amzn-requestid": call.request.request_id}
    return Response(json.dumps(body), 200, headers=headers, media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    body = {"__type": refused.code, "Message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(json.dumps(body), refused.status, headers=headers, media_type=JSON_TYPE)

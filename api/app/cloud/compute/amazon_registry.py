"""Amazon ECR in the JSON protocol: `POST /` with `X-Amz-Target:
AmazonEC2ContainerRegistry_V20150921.<Operation>`.

The repository and image calls are in amazon_registry_ops.py and amazon_registry_images.py. Any call
that needs a part
this machine does not run (layers by the API, lifecycle rules, policies, scanning, replication,
signing and the like) is
refused with a plain sentence, and so is an operation the model does not have. Images are pushed and
pulled with docker
at the OCI data plane, which registry_oci.py serves.
"""

import json
from typing import Any

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import amazon_registry_images as images
from app.cloud.compute import amazon_registry_ops as ops
from app.cloud.compute.registry_errors import Fault, to_refused
from app.cloud.compute.settings_registry import registry_settings

TARGET = "AmazonEC2ContainerRegistry_V20150921."
JSON_TYPE = "application/x-amz-json-1.1"
INTERNAL = Refused("ServerException", "The server failed. Try again.", 500)
STORE = Refused(
    "InvalidParameterException", "A value holds a character that cannot be stored.", 400
)
OFF = "The image registry is off on this machine: set REGISTRY_ENABLED to true."
LAYERS = (
    "Layers go to the registry's own address with docker, not through this call, so it is refused."
)
LIFECYCLE = "Lifecycle rules are not run on this machine, so this call is refused."
POLICY = "Repository and registry policies are not enforced here, so this call is refused."
SCANNING = "Image scanning needs a scanner this machine does not run, so this call is refused."
NOT_HERE = "This feature is not on this machine, so the call is refused."

REFUSED: dict[str, str] = {
    "BatchCheckLayerAvailability": LAYERS,
    "InitiateLayerUpload": LAYERS,
    "UploadLayerPart": LAYERS,
    "CompleteLayerUpload": LAYERS,
    "GetDownloadUrlForLayer": LAYERS,
    "PutLifecyclePolicy": LIFECYCLE,
    "GetLifecyclePolicy": LIFECYCLE,
    "DeleteLifecyclePolicy": LIFECYCLE,
    "StartLifecyclePolicyPreview": LIFECYCLE,
    "GetLifecyclePolicyPreview": LIFECYCLE,
    "SetRepositoryPolicy": POLICY,
    "GetRepositoryPolicy": POLICY,
    "DeleteRepositoryPolicy": POLICY,
    "PutRegistryPolicy": POLICY,
    "GetRegistryPolicy": POLICY,
    "DeleteRegistryPolicy": POLICY,
    "PutImageScanningConfiguration": SCANNING,
    "StartImageScan": SCANNING,
    "DescribeImageScanFindings": SCANNING,
    "BatchGetRepositoryScanningConfiguration": SCANNING,
    "GetRegistryScanningConfiguration": SCANNING,
    "PutRegistryScanningConfiguration": SCANNING,
    "CreatePullThroughCacheRule": NOT_HERE,
    "DeletePullThroughCacheRule": NOT_HERE,
    "DescribePullThroughCacheRules": NOT_HERE,
    "UpdatePullThroughCacheRule": NOT_HERE,
    "ValidatePullThroughCacheRule": NOT_HERE,
    "StartReplicationBackfill": NOT_HERE,
    "StopReplicationBackfill": NOT_HERE,
    "DescribeReplicationBackfillResults": NOT_HERE,
    "ListReplicationBackfills": NOT_HERE,
    "PutReplicationConfiguration": NOT_HERE,
    "PutSigningConfiguration": NOT_HERE,
    "GetSigningConfiguration": NOT_HERE,
    "DeleteSigningConfiguration": NOT_HERE,
    "DescribeImageSigningStatus": NOT_HERE,
    "DescribeImageReplicationStatus": NOT_HERE,
    "CreateRepositoryCreationTemplate": NOT_HERE,
    "DescribeRepositoryCreationTemplates": NOT_HERE,
    "UpdateRepositoryCreationTemplate": NOT_HERE,
    "DeleteRepositoryCreationTemplate": NOT_HERE,
    "GetAccountSetting": NOT_HERE,
    "PutAccountSetting": NOT_HERE,
    "UpdateImageStorageClass": NOT_HERE,
    "ListImageReferrers": NOT_HERE,
    "RegisterPullTimeUpdateExclusion": NOT_HERE,
    "DeregisterPullTimeUpdateExclusion": NOT_HERE,
    "ListPullTimeUpdateExclusions": NOT_HERE,
}

OPERATIONS: dict[str, Any] = {
    "CreateRepository": ops.create_repository,
    "DescribeRepositories": ops.describe_repositories,
    "DeleteRepository": ops.delete_repository,
    "GetAuthorizationToken": ops.get_authorization_token,
    "TagResource": ops.tag_resource,
    "UntagResource": ops.untag_resource,
    "ListTagsForResource": ops.list_tags_for_resource,
    "PutImageTagMutability": ops.put_image_tag_mutability,
    "DescribeRegistry": ops.describe_registry,
    "PutImage": images.put_image,
    "ListImages": images.list_images,
    "DescribeImages": images.describe_images,
    "BatchGetImage": images.batch_get_image,
    "BatchDeleteImage": images.batch_delete_image,
}


def matches(raw_path: str, query: str, headers: Any) -> bool:
    return raw_path == "/" and str(headers.get("x-amz-target", "")).startswith(TARGET)


def _body(raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        raise Refused("SerializationException", "The body is not JSON.", 400) from None
    if not isinstance(doc, dict):
        raise Refused("SerializationException", "The body is not a JSON object.", 400)
    return doc


async def answer(call: Call) -> Response:
    cfg = registry_settings()
    if not cfg.registry_enabled:
        raise Refused("UnsupportedOperation", OFF, 400)
    action = call.request.headers.get("x-amz-target", "").removeprefix(TARGET)
    caller = await auth.amazon_caller(call, "ecr")  # raises Refused when the signature is wrong
    if action in REFUSED:
        raise Refused("UnsupportedOperation", REFUSED[action], 400)
    handler = OPERATIONS.get(action)
    if handler is None:
        raise Refused("UnknownOperationException", "This is not an ECR operation.", 400)
    try:
        result = await handler(call, caller, _body(call.request.body), cfg)
    except Fault as fault:
        raise to_refused(fault, ops.CODES) from None
    return Response(json.dumps(result, separators=(",", ":")), media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    body = json.dumps({"__type": refused.code, "message": refused.message}, separators=(",", ":"))
    return Response(body, refused.status, {"x-amzn-RequestId": request_id}, media_type=JSON_TYPE)

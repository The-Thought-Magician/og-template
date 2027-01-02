"""The gRPC service of Cloud Functions v2 (FunctionService), served over real gRPC.

Each call is turned into the REST call it means (`form`) and answered by the same code as the JSON
door (google_functions.answer), so the key checks, the switches, the answers and the refusals are
the door's own. A refusal ends the call with the status of its HTTP code, as calls.py maps it. A
name that is not of the shape its method takes, as the .proto gives it, is NOT_FOUND, as an unknown
path is for the door. google.longrunning.Operations is served by app/cloud/grpc/operations.py; it
packs a function operation's Any fields with `packed_of`.

The tables are written from google/cloud/functions/v2/functions.proto, google/rpc/status.proto,
google/longrunning/operations.proto and google/type/date.proto of googleapis at their master
branch, read on 2027-01-02. A nested message or enum is named Outer_Inner, and all are built in the
Cloud Functions package.
"""

import base64
import re
from collections.abc import Awaitable, Callable, Mapping
from functools import cache
from typing import Any, Final
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import empty_pb2, json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import google_functions
from app.cloud.grpc import calls, messages, rest
from app.config import Settings

PACKAGE = "google.cloud.functions.v2"
SERVICE = f"{PACKAGE}.FunctionService"
PROTO = (
    "https://github.com/googleapis/googleapis/blob/master/google/cloud/functions/v2/functions.proto"
)
LRO = "google.longrunning.Operation"

# service name -> (address of its .proto, ((method, request, response), ...))
SERVICES: Final[dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    SERVICE: (
        PROTO,
        (
            ("GetFunction", "GetFunctionRequest", "Function"),
            ("ListFunctions", "ListFunctionsRequest", "ListFunctionsResponse"),
            ("CreateFunction", "CreateFunctionRequest", LRO),
            ("UpdateFunction", "UpdateFunctionRequest", LRO),
            ("DeleteFunction", "DeleteFunctionRequest", LRO),
            ("GenerateUploadUrl", "GenerateUploadUrlRequest", "GenerateUploadUrlResponse"),
            ("GenerateDownloadUrl", "GenerateDownloadUrlRequest", "GenerateDownloadUrlResponse"),
            ("ListRuntimes", "ListRuntimesRequest", "ListRuntimesResponse"),
        ),
    ),
}

# name -> ((field name, number, type), ...), as app/cloud/grpc/messages.py reads them
MESSAGES: Final[dict[str, tuple[tuple[str, int, str], ...]]] = {
    "Function": (
        ("name", 1, "string"),
        ("description", 2, "string"),
        ("build_config", 3, "message BuildConfig"),
        ("service_config", 4, "message ServiceConfig"),
        ("event_trigger", 5, "message EventTrigger"),
        ("state", 6, "enum Function_State"),
        ("update_time", 7, "message google.protobuf.Timestamp"),
        ("labels", 8, "map string string"),
        ("state_messages", 9, "repeated message StateMessage"),
        ("environment", 10, "enum Environment"),
        ("url", 14, "string"),
        ("kms_key_name", 25, "string"),
        ("satisfies_pzs", 27, "bool"),
        ("create_time", 28, "message google.protobuf.Timestamp"),
    ),
    "StateMessage": (
        ("severity", 1, "enum StateMessage_Severity"),
        ("type", 2, "string"),
        ("message", 3, "string"),
    ),
    "StorageSource": (
        ("bucket", 1, "string"),
        ("object", 2, "string"),
        ("generation", 3, "int64"),
        ("source_upload_url", 4, "string"),
    ),
    "RepoSource": (
        ("branch_name", 3, "string"),
        ("tag_name", 4, "string"),
        ("commit_sha", 5, "string"),
        ("project_id", 1, "string"),
        ("repo_name", 2, "string"),
        ("dir", 6, "string"),
        ("invert_regex", 7, "bool"),
    ),
    "Source": (
        ("storage_source", 1, "message StorageSource"),
        ("repo_source", 2, "message RepoSource"),
        ("git_uri", 3, "string"),
    ),
    "SourceProvenance": (
        ("resolved_storage_source", 1, "message StorageSource"),
        ("resolved_repo_source", 2, "message RepoSource"),
        ("git_uri", 3, "string"),
    ),
    "BuildConfig": (
        ("automatic_update_policy", 40, "message AutomaticUpdatePolicy"),
        ("on_deploy_update_policy", 41, "message OnDeployUpdatePolicy"),
        ("build", 1, "string"),
        ("runtime", 2, "string"),
        ("entry_point", 3, "string"),
        ("source", 4, "message Source"),
        ("source_provenance", 8, "message SourceProvenance"),
        ("worker_pool", 5, "string"),
        ("environment_variables", 6, "map string string"),
        ("docker_registry", 10, "enum BuildConfig_DockerRegistry"),
        ("docker_repository", 7, "string"),
        ("service_account", 27, "string"),
    ),
    "AutomaticUpdatePolicy": (),
    "OnDeployUpdatePolicy": (("runtime_version", 1, "string"),),
    "ServiceConfig": (
        ("service", 1, "string"),
        ("timeout_seconds", 2, "int32"),
        ("available_memory", 13, "string"),
        ("available_cpu", 22, "string"),
        ("environment_variables", 4, "map string string"),
        ("max_instance_count", 5, "int32"),
        ("min_instance_count", 12, "int32"),
        ("vpc_connector", 6, "string"),
        ("vpc_connector_egress_settings", 7, "enum ServiceConfig_VpcConnectorEgressSettings"),
        ("ingress_settings", 8, "enum ServiceConfig_IngressSettings"),
        ("uri", 9, "string"),
        ("service_account_email", 10, "string"),
        ("all_traffic_on_latest_revision", 16, "bool"),
        ("secret_environment_variables", 17, "repeated message SecretEnvVar"),
        ("secret_volumes", 19, "repeated message SecretVolume"),
        ("revision", 18, "string"),
        ("max_instance_request_concurrency", 20, "int32"),
        ("security_level", 21, "enum ServiceConfig_SecurityLevel"),
        ("binary_authorization_policy", 23, "string"),
    ),
    "SecretEnvVar": (
        ("key", 1, "string"),
        ("project_id", 2, "string"),
        ("secret", 3, "string"),
        ("version", 4, "string"),
    ),
    "SecretVolume_SecretVersion": (("version", 1, "string"), ("path", 2, "string")),
    "SecretVolume": (
        ("mount_path", 1, "string"),
        ("project_id", 2, "string"),
        ("secret", 3, "string"),
        ("versions", 4, "repeated message SecretVolume_SecretVersion"),
    ),
    "EventTrigger": (
        ("trigger", 1, "string"),
        ("trigger_region", 2, "string"),
        ("event_type", 3, "string"),
        ("event_filters", 4, "repeated message EventFilter"),
        ("pubsub_topic", 5, "string"),
        ("service_account_email", 6, "string"),
        ("retry_policy", 7, "enum EventTrigger_RetryPolicy"),
        ("channel", 8, "string"),
        ("service", 9, "string"),
    ),
    "EventFilter": (("attribute", 1, "string"), ("value", 2, "string"), ("operator", 3, "string")),
    "GetFunctionRequest": (("name", 1, "string"), ("revision", 2, "string")),
    "ListFunctionsRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("filter", 4, "string"),
        ("order_by", 5, "string"),
    ),
    "ListFunctionsResponse": (
        ("functions", 1, "repeated message Function"),
        ("next_page_token", 2, "string"),
        ("unreachable", 3, "repeated string"),
    ),
    "CreateFunctionRequest": (
        ("parent", 1, "string"),
        ("function", 2, "message Function"),
        ("function_id", 3, "string"),
    ),
    "UpdateFunctionRequest": (
        ("function", 1, "message Function"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ),
    "DeleteFunctionRequest": (("name", 1, "string"),),
    "GenerateUploadUrlRequest": (
        ("parent", 1, "string"),
        ("kms_key_name", 2, "string"),
        ("environment", 3, "enum Environment"),
    ),
    "GenerateUploadUrlResponse": (
        ("upload_url", 1, "string"),
        ("storage_source", 2, "message StorageSource"),
    ),
    "GenerateDownloadUrlRequest": (("name", 1, "string"),),
    "GenerateDownloadUrlResponse": (("download_url", 1, "string"),),
    "ListRuntimesRequest": (("parent", 1, "string"), ("filter", 2, "string")),
    "Date": (("year", 1, "int32"), ("month", 2, "int32"), ("day", 3, "int32")),
    "ListRuntimesResponse_Runtime": (
        ("name", 1, "string"),
        ("display_name", 5, "string"),
        ("stage", 2, "enum ListRuntimesResponse_RuntimeStage"),
        ("warnings", 3, "repeated string"),
        ("environment", 4, "enum Environment"),
        ("deprecation_date", 6, "message Date"),
        ("decommission_date", 7, "message Date"),
    ),
    "ListRuntimesResponse": (("runtimes", 1, "repeated message ListRuntimesResponse_Runtime"),),
    # The wire form of google.protobuf.Any. The door's "requestResource" has no "@type", and
    # protobuf's JSON parser cannot resolve one for a class of our own pool, so `packed_of` writes
    # the two fields itself.
    "RequestResource": (("type_url", 1, "string"), ("value", 2, "bytes")),
    "OperationMetadata": (
        ("create_time", 1, "message google.protobuf.Timestamp"),
        ("end_time", 2, "message google.protobuf.Timestamp"),
        ("target", 3, "string"),
        ("verb", 4, "string"),
        ("status_detail", 5, "string"),
        ("cancel_requested", 6, "bool"),
        ("api_version", 7, "string"),
        ("request_resource", 8, "message RequestResource"),
        ("stages", 9, "repeated message Stage"),
        ("source_token", 10, "string"),
        ("build_name", 13, "string"),
        ("operation_type", 11, "enum OperationType"),
    ),
    "Stage": (
        ("name", 1, "enum Stage_Name"),
        ("message", 2, "string"),
        ("state", 3, "enum Stage_State"),
        ("resource", 4, "string"),
        ("resource_uri", 5, "string"),
        ("state_messages", 6, "repeated message StateMessage"),
    ),
    "Status": (
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ),
    "Operation": (
        ("name", 1, "string"),
        ("metadata", 2, "message google.protobuf.Any"),
        ("done", 3, "bool"),
        ("error", 4, "message Status"),
        ("response", 5, "message google.protobuf.Any"),
    ),
}


def _values(*names: str) -> tuple[tuple[str, int], ...]:
    """Enum values numbered from 0 in the order the .proto lists them."""
    return tuple((name, number) for number, name in enumerate(names))


ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "OperationType": _values(
        "OPERATIONTYPE_UNSPECIFIED", "CREATE_FUNCTION", "UPDATE_FUNCTION", "DELETE_FUNCTION"
    ),
    "Environment": _values("ENVIRONMENT_UNSPECIFIED", "GEN_1", "GEN_2"),
    "Function_State": _values(
        "STATE_UNSPECIFIED", "ACTIVE", "FAILED", "DEPLOYING", "DELETING", "UNKNOWN"
    ),
    "StateMessage_Severity": _values("SEVERITY_UNSPECIFIED", "ERROR", "WARNING", "INFO"),
    "BuildConfig_DockerRegistry": _values(
        "DOCKER_REGISTRY_UNSPECIFIED", "CONTAINER_REGISTRY", "ARTIFACT_REGISTRY"
    ),
    "ServiceConfig_VpcConnectorEgressSettings": _values(
        "VPC_CONNECTOR_EGRESS_SETTINGS_UNSPECIFIED", "PRIVATE_RANGES_ONLY", "ALL_TRAFFIC"
    ),
    "ServiceConfig_IngressSettings": _values(
        "INGRESS_SETTINGS_UNSPECIFIED",
        "ALLOW_ALL",
        "ALLOW_INTERNAL_ONLY",
        "ALLOW_INTERNAL_AND_GCLB",
    ),
    "ServiceConfig_SecurityLevel": _values(
        "SECURITY_LEVEL_UNSPECIFIED", "SECURE_ALWAYS", "SECURE_OPTIONAL"
    ),
    "EventTrigger_RetryPolicy": _values(
        "RETRY_POLICY_UNSPECIFIED", "RETRY_POLICY_DO_NOT_RETRY", "RETRY_POLICY_RETRY"
    ),
    "ListRuntimesResponse_RuntimeStage": _values(
        "RUNTIME_STAGE_UNSPECIFIED",
        "DEVELOPMENT",
        "ALPHA",
        "BETA",
        "GA",
        "DEPRECATED",
        "DECOMMISSIONED",
    ),
    "Stage_Name": _values(
        "NAME_UNSPECIFIED",
        "ARTIFACT_REGISTRY",
        "BUILD",
        "SERVICE",
        "TRIGGER",
        "SERVICE_ROLLBACK",
        "TRIGGER_ROLLBACK",
    ),
    "Stage_State": _values("STATE_UNSPECIFIED", "NOT_STARTED", "IN_PROGRESS", "COMPLETE"),
}


LOCATION = re.compile(r"projects/[^/]+/locations/[^/]+")
FUNCTION = re.compile(r"projects/[^/]+/locations/[^/]+/functions/[^/]+")

# method -> (REST method, request field that holds the name in the address, its shape, what
# follows the name in the address, request field that is the body)
FORMS: Final[dict[str, tuple[str, str, re.Pattern[str], str, str]]] = {
    "GetFunction": ("GET", "name", FUNCTION, "", ""),
    "ListFunctions": ("GET", "parent", LOCATION, "/functions", ""),
    "CreateFunction": ("POST", "parent", LOCATION, "/functions", "function"),
    "UpdateFunction": ("PATCH", "", FUNCTION, "", "function"),
    "DeleteFunction": ("DELETE", "name", FUNCTION, "", ""),
    "GenerateUploadUrl": ("POST", "parent", LOCATION, "/functions:generateUploadUrl", "*"),
    "GenerateDownloadUrl": ("POST", "name", FUNCTION, ":generateDownloadUrl", "*"),
    "ListRuntimes": ("GET", "parent", LOCATION, "/runtimes", ""),
}
UNKNOWN = Refused("NOT_FOUND", "This Cloud Functions or Cloud Build call is not known.", 404)
UNREADABLE = Refused("INVALID_ARGUMENT", "The request holds a value that has no JSON form.", 400)


def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """The REST (method, path, query, body) of a gRPC call. The update call takes its name from the
    function it sends. A body of "*" is every field that is not in the address; with any other body,
    or none, the other fields are query values."""
    verb, key, shape, suffix, sent = FORMS[path.rsplit("/", 1)[1]]
    payload = dict(body if sent == "*" else body.get(sent, {}))
    name = str(body.get(key, "") if key else payload.get("name", ""))
    if shape.fullmatch(name) is None:
        raise UNKNOWN
    rest_of = {item: value for item, value in body.items() if item not in (key, sent)}
    if sent == "*":
        payload.pop(key)
        rest_of = {}
    return verb, f"/v2/{quote(name, safe='/')}{suffix}", urlencode(rest_of), payload


@cache
def classes() -> dict[str, type[Message]]:
    """The message classes, by their table names, built once."""
    return messages.build(PACKAGE, "google/cloud/functions/v2/serve_table.proto", MESSAGES, ENUMS)


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """The class of each Any field of a function operation's JSON reply, by field name; any other
    reply gives nothing. The REST replies carry no "@type", so the metadata's target and verb say
    what they hold. The metadata's own Any, requestResource, is rewritten in the reply to its wire
    fields, before `rest.message_of` reads it."""
    metadata = reply.get("metadata")
    if not isinstance(metadata, dict) or "/functions/" not in str(metadata.get("target", "")):
        return {}
    table = classes()
    request = metadata.get("requestResource")
    if request is not None:
        resource = json_format.ParseDict(request, table["Function"](), ignore_unknown_fields=True)
        metadata["requestResource"] = {
            "typeUrl": f"type.googleapis.com/{PACKAGE}.Function",
            "value": base64.b64encode(resource.SerializeToString()).decode("ascii"),
        }
    return {
        "metadata": table["OperationMetadata"],
        "response": empty_pb2.Empty if metadata.get("verb") == "delete" else table["Function"],
    }


def _unary(
    method: calls.Method, invoke: calls.Invoke
) -> Callable[[Message, grpc.aio.ServicerContext], Awaitable[Message]]:
    """One method. It is not calls.py's handler because an Operation holds Any fields, which only
    `rest.message_of` packs."""

    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        metadata = {
            key.lower(): value
            for key, value in context.invocation_metadata() or ()
            if isinstance(value, str)
        }
        try:
            try:
                body = json_format.MessageToDict(request)
            except (ValueError, json_format.Error):
                # For example an update mask with a path that is not in lower_snake_case.
                raise UNREADABLE from None
            reply = await invoke(method.path, metadata, body)
        except Refused as refused:
            # abort never returns: it ends the call by raising.
            await context.abort(calls.status_of(refused), refused.message)
        return rest.message_of(reply, method.response, packed_of(reply))

    return call


def _handler(name: str, request: str, response: str, invoke: calls.Invoke) -> grpc.RpcMethodHandler:
    table = classes()
    method = calls.Method(
        f"/{SERVICE}/{name}", table[request], table["Operation" if response == LRO else response]
    )
    return grpc.unary_unary_rpc_method_handler(
        _unary(method, invoke),
        request_deserializer=method.request.FromString,
        response_serializer=method.response.SerializeToString,
    )


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The handler of FunctionService, for the gRPC server."""
    invoke = rest.invoke(
        sessions,
        settings,
        form,
        google_functions.answer,
        store=google_functions.STORE,
        internal=google_functions.INTERNAL,
    )
    return [
        grpc.method_handlers_generic_handler(
            service,
            {
                name: _handler(name, request, response, invoke)
                for name, request, response in methods
            },
        )
        for service, (_, methods) in SERVICES.items()
    ]

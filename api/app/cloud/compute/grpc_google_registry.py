"""The gRPC service of Artifact Registry v1 that the registry part answers, served over real gRPC.

Each call is turned into the REST call it means (`form`) and answered by the same code as the JSON
door (google_registry.answer), so the key checks, the switch, the answers and the refusals are the
door's own. A refusal ends the call with the status of its HTTP code, as calls.py maps it. A name
that is not of the shape its method takes, as the .proto files give it, is NOT_FOUND. The IAM
methods and UpdatePackage are mapped to their REST paths too, and get the door's refusal. The
methods with no REST path here (versions, files, rules, imports, settings and the like) are not in
the table, so gRPC answers them UNIMPLEMENTED.

The door answers an operation where UpdateRepository's .proto gives the Repository, so the
repository is taken out of it. Operations are not served here.

The tables are written from google/devtools/artifactregistry/v1 of googleapis at its master
branch, read on 2027-01-02. The Repository fields for Maven, virtual and remote repositories,
cleanup policies and scanning are left out, as the door reads none of them. The operation and IAM
messages are those of the Cloud Run tables.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import empty_pb2, json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import google_registry, grpc_google
from app.cloud.grpc import calls, messages, rest
from app.config import Settings

PACKAGE = "google.devtools.artifactregistry.v1"
SERVICE = f"{PACKAGE}.ArtifactRegistry"
PROTO = (
    "https://github.com/googleapis/googleapis/blob/master/google/devtools/artifactregistry/v1/"
    "service.proto"
)
LRO = grpc_google.LRO
EMPTY = "google.protobuf.Empty"
UNKNOWN = "This call is not one Artifact Registry serves here."

# service name -> (address of its .proto, ((method, request, response), ...))
SERVICES: Final[dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    SERVICE: (
        PROTO,
        (
            ("ListDockerImages", "ListDockerImagesRequest", "ListDockerImagesResponse"),
            ("GetDockerImage", "GetDockerImageRequest", "DockerImage"),
            ("ListRepositories", "ListRepositoriesRequest", "ListRepositoriesResponse"),
            ("GetRepository", "GetRepositoryRequest", "Repository"),
            ("CreateRepository", "CreateRepositoryRequest", LRO),
            ("UpdateRepository", "UpdateRepositoryRequest", "Repository"),
            ("DeleteRepository", "DeleteRepositoryRequest", LRO),
            ("ListPackages", "ListPackagesRequest", "ListPackagesResponse"),
            ("GetPackage", "GetPackageRequest", "Package"),
            ("UpdatePackage", "UpdatePackageRequest", "Package"),
            ("DeletePackage", "DeletePackageRequest", LRO),
            ("ListTags", "ListTagsRequest", "ListTagsResponse"),
            ("GetTag", "GetTagRequest", "Tag"),
            ("CreateTag", "CreateTagRequest", "Tag"),
            ("UpdateTag", "UpdateTagRequest", "Tag"),
            ("DeleteTag", "DeleteTagRequest", EMPTY),
            ("GetIamPolicy", "GetIamPolicyRequest", "Policy"),
            ("SetIamPolicy", "SetIamPolicyRequest", "Policy"),
            ("TestIamPermissions", "TestIamPermissionsRequest", "TestIamPermissionsResponse"),
        ),
    ),
}

_SHARED = (
    "AuditConfig",
    "AuditLogConfig",
    "Binding",
    "Expr",
    "GetIamPolicyRequest",
    "GetPolicyOptions",
    "Operation",
    "Policy",
    "SetIamPolicyRequest",
    "Status",
    "TestIamPermissionsRequest",
    "TestIamPermissionsResponse",
)
_NAME = (("name", 1, "string"),)
_PAGED = (("parent", 1, "string"), ("page_size", 2, "int32"), ("page_token", 3, "string"))

# name -> ((field name, number, type), ...), as app/cloud/grpc/messages.py reads them
MESSAGES: Final[dict[str, tuple[tuple[str, int, str], ...]]] = {
    **{name: grpc_google.MESSAGES[name] for name in _SHARED},
    "CreateRepositoryRequest": (
        ("parent", 1, "string"),
        ("repository_id", 2, "string"),
        ("repository", 3, "message Repository"),
    ),
    "CreateTagRequest": (
        ("parent", 1, "string"),
        ("tag_id", 2, "string"),
        ("tag", 3, "message Tag"),
    ),
    "DeletePackageRequest": _NAME,
    "DeleteRepositoryRequest": _NAME,
    "DeleteTagRequest": _NAME,
    "DockerImage": (
        ("name", 1, "string"),
        ("uri", 2, "string"),
        ("tags", 3, "repeated string"),
        ("image_size_bytes", 4, "int64"),
        ("upload_time", 5, "message google.protobuf.Timestamp"),
        ("media_type", 6, "string"),
        ("build_time", 7, "message google.protobuf.Timestamp"),
        ("update_time", 8, "message google.protobuf.Timestamp"),
        ("artifact_type", 9, "string"),
        ("image_manifests", 11, "repeated message ImageManifest"),
    ),
    "GetDockerImageRequest": _NAME,
    "GetPackageRequest": _NAME,
    "GetRepositoryRequest": _NAME,
    "GetTagRequest": _NAME,
    "ImageManifest": (
        ("architecture", 1, "string"),
        ("os", 2, "string"),
        ("digest", 3, "string"),
        ("media_type", 4, "string"),
        ("os_version", 5, "string"),
        ("os_features", 6, "repeated string"),
        ("variant", 7, "string"),
    ),
    "ListDockerImagesRequest": (*_PAGED, ("order_by", 4, "string")),
    "ListDockerImagesResponse": (
        ("docker_images", 1, "repeated message DockerImage"),
        ("next_page_token", 2, "string"),
    ),
    "ListPackagesRequest": _PAGED,
    "ListPackagesResponse": (
        ("packages", 1, "repeated message Package"),
        ("next_page_token", 2, "string"),
    ),
    "ListRepositoriesRequest": (*_PAGED, ("filter", 4, "string"), ("order_by", 5, "string")),
    "ListRepositoriesResponse": (
        ("repositories", 1, "repeated message Repository"),
        ("next_page_token", 2, "string"),
    ),
    "ListTagsRequest": (*_PAGED, ("filter", 4, "string")),
    "ListTagsResponse": (
        ("tags", 1, "repeated message Tag"),
        ("next_page_token", 2, "string"),
    ),
    "Package": (
        ("name", 1, "string"),
        ("display_name", 2, "string"),
        ("create_time", 5, "message google.protobuf.Timestamp"),
        ("update_time", 6, "message google.protobuf.Timestamp"),
        ("annotations", 7, "map string string"),
    ),
    "Repository": (
        ("name", 1, "string"),
        ("format", 2, "enum Repository_Format"),
        ("description", 3, "string"),
        ("labels", 4, "map string string"),
        ("create_time", 5, "message google.protobuf.Timestamp"),
        ("update_time", 6, "message google.protobuf.Timestamp"),
        ("kms_key_name", 8, "string"),
        ("mode", 10, "enum Repository_Mode"),
        ("size_bytes", 13, "int64"),
        ("satisfies_pzs", 16, "bool"),
        ("docker_config", 17, "message Repository_DockerRepositoryConfig"),
        ("cleanup_policy_dry_run", 18, "bool"),
        ("disallow_unspecified_mode", 21, "bool"),
        ("satisfies_pzi", 22, "bool"),
        ("registry_uri", 26, "string"),
    ),
    "Repository_DockerRepositoryConfig": (("immutable_tags", 1, "bool"),),
    "Tag": (
        ("name", 1, "string"),
        ("version", 2, "string"),
    ),
    "UpdatePackageRequest": (
        ("package", 1, "message Package"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ),
    "UpdateRepositoryRequest": (
        ("repository", 1, "message Repository"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ),
    "UpdateTagRequest": (
        ("tag", 1, "message Tag"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ),
}

ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "AuditLogConfig_LogType": grpc_google.ENUMS["AuditLogConfig_LogType"],
    "Repository_Format": (
        ("FORMAT_UNSPECIFIED", 0),
        ("DOCKER", 1),
        ("MAVEN", 2),
        ("NPM", 3),
        ("APT", 5),
        ("YUM", 6),
        ("PYTHON", 8),
        ("KFP", 9),
        ("GO", 10),
        ("GENERIC", 11),
        ("RUBY", 12),
    ),
    "Repository_Mode": (
        ("MODE_UNSPECIFIED", 0),
        ("STANDARD_REPOSITORY", 1),
        ("VIRTUAL_REPOSITORY", 2),
        ("REMOTE_REPOSITORY", 3),
    ),
}


@dataclass(frozen=True)
class Route:
    """The REST call one method means. `name` is the pattern the resource name must match after
    the location; `key` is the request field that holds that name. `tail` is added to the path,
    `sub` is the request field that is the body (and holds the name of a PATCH), and `query` are
    the request fields that the REST route reads as query values."""

    verb: str
    name: str = ""
    key: str = "name"
    tail: str = ""
    sub: str | None = None
    query: tuple[str, ...] = ()
    body: bool = False


_ID = "[^/]+"
_REPO = f"/repositories/{_ID}"
_IMAGE = f"{_REPO}/dockerImages/{_ID}"
_PACKAGE = f"{_REPO}/packages/{_ID}"
_TAG = f"{_PACKAGE}/tags/{_ID}"
_PAGE = ("pageSize", "pageToken")

ROUTES: Final[dict[str, Route]] = {
    "ListDockerImages": Route("GET", _REPO, key="parent", tail="/dockerImages", query=_PAGE),
    "GetDockerImage": Route("GET", _IMAGE),
    "ListRepositories": Route("GET", key="parent", tail="/repositories", query=_PAGE),
    "GetRepository": Route("GET", _REPO),
    "CreateRepository": Route(
        "POST", key="parent", tail="/repositories", sub="repository", query=("repositoryId",)
    ),
    "UpdateRepository": Route("PATCH", _REPO, sub="repository", query=("updateMask",)),
    "DeleteRepository": Route("DELETE", _REPO),
    "ListPackages": Route("GET", _REPO, key="parent", tail="/packages", query=_PAGE),
    "GetPackage": Route("GET", _PACKAGE),
    "UpdatePackage": Route("PATCH", _PACKAGE, sub="package", query=("updateMask",)),
    "DeletePackage": Route("DELETE", _PACKAGE),
    "ListTags": Route("GET", _PACKAGE, key="parent", tail="/tags", query=_PAGE),
    "GetTag": Route("GET", _TAG),
    "CreateTag": Route("POST", _PACKAGE, key="parent", tail="/tags", sub="tag", query=("tagId",)),
    "UpdateTag": Route("PATCH", _TAG, sub="tag", query=("updateMask",)),
    "DeleteTag": Route("DELETE", _TAG),
    "GetIamPolicy": Route("GET", _REPO, key="resource", tail=":getIamPolicy"),
    "SetIamPolicy": Route("POST", _REPO, key="resource", tail=":setIamPolicy", body=True),
    "TestIamPermissions": Route(
        "POST", _REPO, key="resource", tail=":testIamPermissions", body=True
    ),
}


def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """The REST method, path, query string and body of one gRPC call with this JSON request. A
    "%" in a name is kept, as a package name holds "%2F" for a slash."""
    route = ROUTES[path.rsplit("/", 1)[1]]
    # The request of an update has no name of its own: it is inside the message that changes.
    changed = route.verb == "PATCH"
    source = body.get(route.sub or "", {}) if changed else body
    name = str(source.get("name" if changed else route.key, ""))
    if re.fullmatch(f"projects/{_ID}/locations/{_ID}{route.name}", name) is None:
        raise Refused("NOT_FOUND", UNKNOWN, 404)
    query = urlencode({key: str(body[key]) for key in route.query if key in body})
    payload: dict[str, Any] = {}
    if route.sub:
        payload = dict(body.get(route.sub, {}))
    elif route.body:
        payload = {key: item for key, item in body.items() if key != route.key}
    return route.verb, f"/v1/{quote(name, safe='/%')}{route.tail}", query, payload


@cache
def _classes() -> dict[str, type[Message]]:
    """The message classes of the tables, built once, at first use."""
    return messages.build(
        PACKAGE, "google/devtools/artifactregistry/v1/serve_table.proto", MESSAGES, ENUMS
    )


def _cls(name: str) -> type[Message]:
    if name == EMPTY:
        return empty_pb2.Empty
    return _classes()["Operation" if name == LRO else name]


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """For each Any field of a reply that has an "@type" of a class of these tables, that class."""
    by_name = {cls.DESCRIPTOR.full_name: cls for cls in _classes().values()}
    packed: dict[str, type[Message]] = {}
    for field in ("metadata", "response"):
        value = reply.get(field)
        if isinstance(value, Mapping):
            cls = by_name.get(str(value.get("@type", "")).rsplit("/", 1)[-1])
            if cls is not None:
                packed[field] = cls
    return packed


def _shaped(method: str, reply: Mapping[str, Any]) -> Mapping[str, Any]:
    """The door's reply as the .proto types the method: UpdateRepository's repository taken out of
    its operation, and the "@type" that the door leaves off a created repository's response."""
    if method == "UpdateRepository":
        return reply["response"]
    if method == "CreateRepository":
        url = f"type.googleapis.com/{PACKAGE}.Repository"
        return {**reply, "response": {**reply["response"], "@type": url}}
    return reply


Handle = Callable[[Message, grpc.aio.ServicerContext], Awaitable[Message]]


def _unary(method: calls.Method, invoke: calls.Invoke) -> Handle:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        metadata = {
            key.lower(): value
            for key, value in (context.invocation_metadata() or ())
            if isinstance(value, str)
        }
        try:
            body = json_format.MessageToDict(request)
        except json_format.SerializeToJsonError:
            # A field mask path that is not in snake case has no JSON form.
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "The update mask is not valid.")
        try:
            reply = await invoke(method.path, metadata, body)
        except Refused as refused:
            await context.abort(calls.status_of(refused), refused.message)  # abort never returns
        reply = _shaped(method.path.rsplit("/", 1)[1], reply)
        return rest.message_of(reply, method.response, packed_of(reply))

    return call


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The gRPC service of Artifact Registry, for the server to add."""
    invoke = rest.invoke(
        sessions,
        settings,
        form,
        google_registry.answer,
        store=google_registry.STORE,
        internal=google_registry.INTERNAL,
    )
    handlers: dict[str, grpc.RpcMethodHandler] = {}
    for name, request, response in SERVICES[SERVICE][1]:
        method = calls.Method(f"/{SERVICE}/{name}", _cls(request), _cls(response))
        handlers[name] = grpc.unary_unary_rpc_method_handler(
            _unary(method, invoke),
            request_deserializer=method.request.FromString,
            response_serializer=method.response.SerializeToString,
        )
    return [grpc.method_handlers_generic_handler(SERVICE, handlers)]

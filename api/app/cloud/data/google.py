"""Firestore and Bigtable over REST: the router, the answer and the error shape.

The address picks the service: `/v1/projects/P/databases...` is Firestore, and `/v2/projects/P/
instances...` is Bigtable (its data calls and its admin calls). Each route names the gRPC method it
stands for, and the same handlers answer the gRPC server, so the two never disagree.

The gRPC server (app/cloud/grpc) is a separate piece; the official Firestore and Bigtable clients
speak gRPC and reach us through it.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, unquote

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.data import google_bigtable as bigtable
from app.cloud.data import google_bt_admin as bt_admin
from app.cloud.data import google_bt_changes as bt_changes
from app.cloud.data import google_bt_copies as bt_copies
from app.cloud.data import google_firestore as firestore
from app.cloud.data import google_fs_admin as fs_admin
from app.cloud.data import google_fs_backup as fs_backup
from app.cloud.data import google_fs_indexes as fs_indexes
from app.cloud.data import google_fs_routes as fs_routes
from app.cloud.data import google_names as n
from app.cloud.data.google_names import Scope, scope_of
from app.cloud.data.settings_google import load as load_settings
from app.models import CloudKey

INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
OFF = Refused(
    "UNAVAILABLE",
    "Firestore and Bigtable calls are off on this server. The owner turns them on with "
    "GOOGLE_DATA_ENABLED=true.",
    503,
)
FIRESTORE = re.compile(r"/v1/projects/[^/]+/databases(/|:|$)")
# Firestore's location calls are refused by name. Secret Manager has the same addresses, so they are
# Firestore's only when the Host names Firestore.
FIRESTORE_LOCATIONS = re.compile(r"/v1/projects/[^/]+/locations(/[^/]+)?$")
# Firestore lists the backups of all locations under the `-` location, and of every location but
# ours: Secret Manager keeps its backups in our region (see defers_to_secrets).
FIRESTORE_BACKUPS = re.compile(r"/v1/projects/[^/]+/locations/([^/]+)/backups(/|:|$)")
BIGTABLE = re.compile(r"/v2/projects/[^/]+/instances(/|:|$)")
# Query keys that are repeated lists (a field path list), as the REST form sends them.
REPEATED = {"mask.fieldPaths", "updateMask.fieldPaths", "updateMask.paths"}
BOOLEAN = {"currentDocument.exists", "showMissing", "recursive", "ignoreWarnings", "reversed"}
FIRESTORE_VERBS = {
    "batchGet": "BatchGetDocuments",
    "batchWrite": "BatchWrite",
    "beginTransaction": "BeginTransaction",
    "commit": "Commit",
    "rollback": "Rollback",
    "runQuery": "RunQuery",
    "runAggregationQuery": "RunAggregationQuery",
    "partitionQuery": "PartitionQuery",
    "listCollectionIds": "ListCollectionIds",
    "executePipeline": "ExecutePipeline",
    "write": "Write",
    "listen": "Listen",
}
PARENT_VERBS = {"runQuery", "runAggregationQuery", "partitionQuery", "listCollectionIds"}


@dataclass(frozen=True)
class Route:
    service: (
        str  # "firestore", "bigtable" or "bigtableadmin"; the sign-in audience is the same name
    )
    method: str
    request: dict[str, Any]


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if FIRESTORE_LOCATIONS.match(raw_path) is not None:
        return google_hosts.named(headers) == "firestore"
    firestore = (
        FIRESTORE.match(raw_path) is not None or FIRESTORE_BACKUPS.match(raw_path) is not None
    )
    if firestore:
        return google_hosts.only(headers, "firestore")
    return BIGTABLE.match(raw_path) is not None and google_hosts.only(
        headers, "bigtable", "bigtableadmin"
    )


def defers_to_secrets(raw_path: str, headers: Mapping[str, str], region: str) -> bool:
    """Whether a call is a backup of our own region that Secret Manager answers: its backups are
    regional, so with no Host that names an API, this part gives the call up (the server then asks
    the secrets part)."""
    found = FIRESTORE_BACKUPS.match(raw_path)
    return found is not None and found.group(1) == region and google_hosts.named(headers) is None


def render(refused: Refused, request_id: str) -> Response:
    """The Google error body: code, message, status, and an ErrorInfo detail."""
    body = {
        "error": {
            "code": refused.status,
            "message": refused.message,
            "status": refused.code,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": refused.code,
                    "domain": "googleapis.com",
                    "metadata": {"requestId": request_id},
                }
            ],
        }
    }
    return Response(json.dumps(body), refused.status, media_type="application/json")


def _query(query: str) -> dict[str, Any]:
    """Query keys as a nested dict: `mask.fieldPaths=a` becomes {"mask": {"fieldPaths": ["a"]}}."""
    out: dict[str, Any] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        parts = key.split(".")
        node = out
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise n.bad(f"The query key {key} names a field that is also a value.")
        leaf = parts[-1]
        # `a.b=2&a=1`: a name that already holds fields cannot take a value too, whatever the order.
        if isinstance(node.get(leaf), dict):
            raise n.bad(f"The query key {key} names a field that is also a value.")
        if key in REPEATED:
            # A repeated key always holds a list, so a value can only join that list.
            node.setdefault(leaf, []).append(value)
        elif key in BOOLEAN:
            node[leaf] = value == "true"
        else:
            node[leaf] = value
    return out


def _body(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        found = json.loads(raw)
    except ValueError:
        raise n.bad("The body is not JSON.") from None
    if not isinstance(found, dict):
        raise n.bad("The body is a JSON object.")
    return found


def _unknown() -> Refused:
    return Refused("NOT_FOUND", "This Firestore or Bigtable call is not known.", 404)


DB = r"projects/(?P<p>[^/]+)/databases/(?P<d>[^/:]+)"
GROUP = DB + r"/collectionGroups/(?P<c>[^/]+)"
# Firestore admin routes: (HTTP method, path after /v1/, gRPC method, builder(groups, body, query)).
FIRESTORE_ADMIN: list[tuple[str, str, str, Any]] = [
    (
        "GET",
        r"projects/(?P<p>[^/]+)/databases",
        "ListDatabases",
        lambda g, b, q: {**q, "parent": "projects/{p}".format(**g)},
    ),
    (
        "POST",
        r"projects/(?P<p>[^/]+)/databases",
        "CreateDatabase",
        lambda g, b, q: {
            "parent": "projects/{p}".format(**g),
            "databaseId": q.get("databaseId", ""),
            "database": b,
        },
    ),
    ("GET", DB, "GetDatabase", lambda g, b, q: {"name": "projects/{p}/databases/{d}".format(**g)}),
    (
        "PATCH",
        DB,
        "UpdateDatabase",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}".format(**g),
            "database": b,
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        DB,
        "DeleteDatabase",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}".format(**g),
            "etag": q.get("etag", ""),
        },
    ),
    (
        "POST",
        DB + r":bulkDeleteDocuments",
        "BulkDeleteDocuments",
        lambda g, b, q: {**b, "name": "projects/{p}/databases/{d}".format(**g)},
    ),
    (
        "GET",
        GROUP + r"/indexes",
        "ListIndexes",
        lambda g, b, q: {
            **q,
            "parent": "projects/{p}/databases/{d}/collectionGroups/{c}".format(**g),
        },
    ),
    (
        "POST",
        GROUP + r"/indexes",
        "CreateIndex",
        lambda g, b, q: {
            "parent": "projects/{p}/databases/{d}/collectionGroups/{c}".format(**g),
            "index": b,
        },
    ),
    (
        "GET",
        GROUP + r"/indexes/(?P<i>[^/]+)",
        "GetIndex",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}/collectionGroups/{c}/indexes/{i}".format(**g)
        },
    ),
    (
        "DELETE",
        GROUP + r"/indexes/(?P<i>[^/]+)",
        "DeleteIndex",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}/collectionGroups/{c}/indexes/{i}".format(**g)
        },
    ),
    (
        "GET",
        GROUP + r"/fields",
        "ListFields",
        lambda g, b, q: {
            **q,
            "parent": "projects/{p}/databases/{d}/collectionGroups/{c}".format(**g),
        },
    ),
    (
        "GET",
        GROUP + r"/fields/(?P<f>[^/]+)",
        "GetField",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}/collectionGroups/{c}/fields/{f}".format(**g)
        },
    ),
    (
        "PATCH",
        GROUP + r"/fields/(?P<f>[^/]+)",
        "UpdateField",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}/collectionGroups/{c}/fields/{f}".format(**g),
            "field": b,
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "GET",
        DB + r"/operations",
        "ListOperations",
        lambda g, b, q: {**q, "name": "projects/{p}/databases/{d}/operations".format(**g)},
    ),
    (
        "GET",
        DB + r"/operations/(?P<o>[^/]+)",
        "GetOperation",
        lambda g, b, q: {"name": "projects/{p}/databases/{d}/operations/{o}".format(**g)},
    ),
    (
        "DELETE",
        DB + r"/operations/(?P<o>[^/]+)",
        "DeleteOperation",
        lambda g, b, q: {"name": "projects/{p}/databases/{d}/operations/{o}".format(**g)},
    ),
    (
        "POST",
        DB + r"/operations/(?P<o>[^/]+):cancel",
        "CancelOperation",
        lambda g, b, q: {"name": "projects/{p}/databases/{d}/operations/{o}".format(**g)},
    ),
]
FIRESTORE_ADMIN += fs_routes.ROUTES
# Admin calls this server refuses by name: the admin module holds the reason for each.
FIRESTORE_REFUSED_ADMIN: list[tuple[str, str, str]] = [
    ("POST", DB + r":exportDocuments", "ExportDocuments"),
    ("POST", DB + r":importDocuments", "ImportDocuments"),
    ("GET", DB + r"/changeStreams", "ListChangeStreams"),
    ("POST", DB + r"/changeStreams", "CreateChangeStream"),
    ("GET", DB + r"/changeStreams/[^/]+", "GetChangeStream"),
    ("DELETE", DB + r"/changeStreams/[^/]+", "DeleteChangeStream"),
    ("GET", DB + r"/userCreds", "ListUserCreds"),
    ("POST", DB + r"/userCreds", "CreateUserCreds"),
    ("GET", DB + r"/userCreds/[^/]+", "GetUserCreds"),
    ("DELETE", DB + r"/userCreds/[^/]+", "DeleteUserCreds"),
    ("POST", DB + r"/userCreds/[^/]+:enable", "EnableUserCreds"),
    ("POST", DB + r"/userCreds/[^/]+:disable", "DisableUserCreds"),
    ("POST", DB + r"/userCreds/[^/]+:resetPassword", "ResetUserPassword"),
    ("GET", r"projects/[^/]+/locations", "ListLocations"),
    ("GET", r"projects/[^/]+/locations/[^/]+", "GetLocation"),
]


def _admin(method: str, rest: str, query: dict[str, Any], body: dict[str, Any]) -> Route | None:
    """The admin route of a path after /v1/, or None when the path is not an admin path."""
    for http, pattern, name, build in FIRESTORE_ADMIN:
        if http != method:
            continue
        found = re.fullmatch(pattern, rest)
        if found is not None:
            groups = {key: value for key, value in found.groupdict().items() if value}
            return Route("firestore", name, build(groups, body, query))
    for http, pattern, name in FIRESTORE_REFUSED_ADMIN:
        if http == method and re.fullmatch(pattern, rest) is not None:
            raise Refused("UNIMPLEMENTED", fs_admin.REFUSED[name], 501)
    return None


def _firestore(method: str, rest: str, query: dict[str, Any], body: dict[str, Any]) -> Route:
    """`rest` is the path after /v1/. A verb is the part after the last colon."""
    admin = _admin(method, rest, query, body)
    if admin is not None:
        return admin
    head, _, verb = rest.rpartition(":")
    if verb and verb in FIRESTORE_VERBS and head:
        name = FIRESTORE_VERBS[verb]
        # The path comes last, so a query or body key cannot name another database or parent.
        if verb in PARENT_VERBS:
            return Route("firestore", name, {**query, **body, "parent": head})
        database = head[: -len("/documents")] if head.endswith("/documents") else head
        return Route("firestore", name, {**query, **body, "database": database})
    if not rest.startswith("projects/") or "/documents/" not in rest:
        raise _unknown()
    segments = rest.split("/documents/", 1)[1].split("/")
    parent, _, last = rest.rpartition("/")
    if method == "GET" and len(segments) % 2 == 0:
        return Route("firestore", "GetDocument", {**query, "name": rest})
    if method == "GET":
        return Route(
            "firestore", "ListDocuments", {**query, "parent": parent, "collectionId": last}
        )
    if method == "PATCH" and len(segments) % 2 == 0:
        document = {**body, "name": rest}
        return Route("firestore", "UpdateDocument", {**query, "document": document})
    if method == "DELETE" and len(segments) % 2 == 0:
        return Route("firestore", "DeleteDocument", {**query, "name": rest})
    if method == "POST" and len(segments) % 2 == 1:
        return Route(
            "firestore",
            "CreateDocument",
            {**query, "parent": parent, "collectionId": last, "document": body},
        )
    raise _unknown()


# Bigtable routes: (HTTP method, path pattern after /v2/, gRPC method, the request builder).
P = r"projects/(?P<p>[^/]+)/instances/(?P<i>[^/:]+)"
INST = "projects/{p}/instances/{i}"
T = INST + "/tables/{t}"
C = INST + "/clusters/{c}"
A = INST + "/appProfiles/{a}"
Build = Any
BIGTABLE_ROUTES: list[tuple[str, str, str, str, Build]] = [
    # (HTTP, pattern, gRPC method, service, builder(groups, body, query) -> request)
    (
        "GET",
        r"projects/(?P<p>[^/:]+)/instances",
        "ListInstances",
        "bigtableadmin",
        lambda g, b, q: {**q, "parent": "projects/{p}".format(**g)},
    ),
    (
        "POST",
        r"projects/(?P<p>[^/:]+)/instances",
        "CreateInstance",
        "bigtableadmin",
        lambda g, b, q: {**b, "parent": "projects/{p}".format(**g)},
    ),
    ("GET", P, "GetInstance", "bigtableadmin", lambda g, b, q: {"name": INST.format(**g)}),
    ("PUT", P, "UpdateInstance", "bigtableadmin", lambda g, b, q: {**b, "name": INST.format(**g)}),
    (
        "PATCH",
        P,
        "PartialUpdateInstance",
        "bigtableadmin",
        lambda g, b, q: {**q, "instance": {**b, "name": INST.format(**g)}},
    ),
    ("DELETE", P, "DeleteInstance", "bigtableadmin", lambda g, b, q: {"name": INST.format(**g)}),
    (
        "GET",
        P + "/clusters",
        "ListClusters",
        "bigtableadmin",
        lambda g, b, q: {"parent": INST.format(**g)},
    ),
    (
        "POST",
        P + "/clusters",
        "CreateCluster",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": INST.format(**g),
            "clusterId": q.get("clusterId", ""),
            "cluster": b,
        },
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)",
        "GetCluster",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g)},
    ),
    (
        "PUT",
        P + "/clusters/(?P<c>[^/:]+)",
        "UpdateCluster",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g), "cluster": b},
    ),
    (
        "PATCH",
        P + "/clusters/(?P<c>[^/:]+)",
        "PartialUpdateCluster",
        "bigtableadmin",
        lambda g, b, q: {**q, "cluster": {**b, "name": C.format(**g)}},
    ),
    (
        "DELETE",
        P + "/clusters/(?P<c>[^/:]+)",
        "DeleteCluster",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g)},
    ),
    (
        "GET",
        P + "/appProfiles",
        "ListAppProfiles",
        "bigtableadmin",
        lambda g, b, q: {"parent": INST.format(**g)},
    ),
    (
        "POST",
        P + "/appProfiles",
        "CreateAppProfile",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": INST.format(**g),
            "appProfileId": q.get("appProfileId", ""),
            "appProfile": b,
        },
    ),
    (
        "GET",
        P + "/appProfiles/(?P<a>[^/:]+)",
        "GetAppProfile",
        "bigtableadmin",
        lambda g, b, q: {"name": A.format(**g)},
    ),
    (
        "PATCH",
        P + "/appProfiles/(?P<a>[^/:]+)",
        "UpdateAppProfile",
        "bigtableadmin",
        lambda g, b, q: {**q, "appProfile": {**b, "name": A.format(**g)}},
    ),
    (
        "DELETE",
        P + "/appProfiles/(?P<a>[^/:]+)",
        "DeleteAppProfile",
        "bigtableadmin",
        lambda g, b, q: {"name": A.format(**g)},
    ),
    (
        "GET",
        P + "/tables",
        "ListTables",
        "bigtableadmin",
        lambda g, b, q: {"parent": INST.format(**g)},
    ),
    (
        "POST",
        P + "/tables",
        "CreateTable",
        "bigtableadmin",
        lambda g, b, q: {**b, "parent": INST.format(**g)},
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+)",
        "GetTable",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g)},
    ),
    (
        "PATCH",
        P + "/tables/(?P<t>[^/:]+)",
        "UpdateTable",
        "bigtableadmin",
        lambda g, b, q: {**q, "table": {**b, "name": T.format(**g)}},
    ),
    (
        "DELETE",
        P + "/tables/(?P<t>[^/:]+)",
        "DeleteTable",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):undelete",
        "UndeleteTable",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):modifyColumnFamilies",
        "ModifyColumnFamilies",
        "bigtableadmin",
        lambda g, b, q: {**b, "name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):dropRowRange",
        "DropRowRange",
        "bigtableadmin",
        lambda g, b, q: {**b, "name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):checkConsistency",
        "CheckConsistency",
        "bigtableadmin",
        lambda g, b, q: {**b, "name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):generateConsistencyToken",
        "GenerateConsistencyToken",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):readRows",
        "ReadRows",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+):sampleRowKeys",
        "SampleRowKeys",
        "bigtable",
        lambda g, b, q: {**q, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):mutateRow",
        "MutateRow",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):mutateRows",
        "MutateRows",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):checkAndMutateRow",
        "CheckAndMutateRow",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):readModifyWriteRow",
        "ReadModifyWriteRow",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):readChangeStream",
        "ReadChangeStream",
        "bigtable",
        lambda g, b, q: {**b, "tableName": T.format(**g)},
    ),
    (
        "POST",
        P + ":ping",
        "PingAndWarm",
        "bigtable",
        lambda g, b, q: {**b, "name": INST.format(**g)},
    ),
    (
        "POST",
        P + ":prepareQuery",
        "PrepareQuery",
        "bigtable",
        lambda g, b, q: {**b, "instanceName": INST.format(**g)},
    ),
    (
        "POST",
        P + ":executeQuery",
        "ExecuteQuery",
        "bigtable",
        lambda g, b, q: {**b, "instanceName": INST.format(**g)},
    ),
    (
        "POST",
        P + ":getIamPolicy",
        "GetIamPolicy",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": INST.format(**g)},
    ),
    (
        "POST",
        P + ":setIamPolicy",
        "SetIamPolicy",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": INST.format(**g)},
    ),
    (
        "POST",
        P + ":testIamPermissions",
        "TestIamPermissions",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": INST.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):getIamPolicy",
        "GetIamPolicy",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):setIamPolicy",
        "SetIamPolicy",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": T.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):testIamPermissions",
        "TestIamPermissions",
        "bigtableadmin",
        lambda g, b, q: {**b, "resource": T.format(**g)},
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)/hotTablets",
        "ListHotTablets",
        "bigtableadmin",
        lambda g, b, q: {**q, "parent": C.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+):snapshot",
        "SnapshotTable",
        "bigtableadmin",
        lambda g, b, q: {**b, "name": T.format(**g)},
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)/snapshots",
        "ListSnapshots",
        "bigtableadmin",
        lambda g, b, q: {**q, "parent": C.format(**g)},
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)/snapshots/(?P<s>[^/:]+)",
        "GetSnapshot",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g) + "/snapshots/" + g["s"]},
    ),
    (
        "DELETE",
        P + "/clusters/(?P<c>[^/:]+)/snapshots/(?P<s>[^/:]+)",
        "DeleteSnapshot",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g) + "/snapshots/" + g["s"]},
    ),
    (
        "POST",
        P + "/tables:createFromSnapshot",
        "CreateTableFromSnapshot",
        "bigtableadmin",
        lambda g, b, q: {**b, "parent": INST.format(**g)},
    ),
    (
        "POST",
        P + "/clusters/(?P<c>[^/:]+)/backups",
        "CreateBackup",
        "bigtableadmin",
        lambda g, b, q: {"parent": C.format(**g), "backupId": q.get("backupId", ""), "backup": b},
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)/backups",
        "ListBackups",
        "bigtableadmin",
        lambda g, b, q: {**q, "parent": C.format(**g)},
    ),
    (
        "GET",
        P + "/clusters/(?P<c>[^/:]+)/backups/(?P<b>[^/:]+)",
        "GetBackup",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g) + "/backups/" + g["b"]},
    ),
    (
        "PATCH",
        P + "/clusters/(?P<c>[^/:]+)/backups/(?P<b>[^/:]+)",
        "UpdateBackup",
        "bigtableadmin",
        lambda g, b, q: {
            "backup": {**b, "name": C.format(**g) + "/backups/" + g["b"]},
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        P + "/clusters/(?P<c>[^/:]+)/backups/(?P<b>[^/:]+)",
        "DeleteBackup",
        "bigtableadmin",
        lambda g, b, q: {"name": C.format(**g) + "/backups/" + g["b"]},
    ),
    (
        "POST",
        P + "/clusters/(?P<c>[^/:]+)/backups:copy",
        "CopyBackup",
        "bigtableadmin",
        lambda g, b, q: {**b, "parent": C.format(**g)},
    ),
    (
        "POST",
        P + "/tables:restore",
        "RestoreTable",
        "bigtableadmin",
        lambda g, b, q: {**b, "parent": INST.format(**g)},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews",
        "CreateAuthorizedView",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": T.format(**g),
            "authorizedViewId": q.get("authorizedViewId", ""),
            "authorizedView": b,
        },
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews",
        "ListAuthorizedViews",
        "bigtableadmin",
        lambda g, b, q: {"parent": T.format(**g)},
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews/(?P<v>[^/:]+)",
        "GetAuthorizedView",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g) + "/authorizedViews/" + g["v"]},
    ),
    (
        "PATCH",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews/(?P<v>[^/:]+)",
        "UpdateAuthorizedView",
        "bigtableadmin",
        lambda g, b, q: {
            "authorizedView": {**b, "name": T.format(**g) + "/authorizedViews/" + g["v"]},
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews/(?P<v>[^/:]+)",
        "DeleteAuthorizedView",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g) + "/authorizedViews/" + g["v"]},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+)/authorizedViews/(?P<v>[^/:]+):readRows",
        "ReadRows",
        "bigtable",
        lambda g, b, q: {**b, "authorizedViewName": T.format(**g) + "/authorizedViews/" + g["v"]},
    ),
    (
        "POST",
        P + "/tables/(?P<t>[^/:]+)/schemaBundles",
        "CreateSchemaBundle",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": T.format(**g),
            "schemaBundleId": q.get("schemaBundleId", ""),
            "schemaBundle": b,
        },
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+)/schemaBundles",
        "ListSchemaBundles",
        "bigtableadmin",
        lambda g, b, q: {"parent": T.format(**g)},
    ),
    (
        "GET",
        P + "/tables/(?P<t>[^/:]+)/schemaBundles/(?P<s>[^/:]+)",
        "GetSchemaBundle",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g) + "/schemaBundles/" + g["s"]},
    ),
    (
        "PATCH",
        P + "/tables/(?P<t>[^/:]+)/schemaBundles/(?P<s>[^/:]+)",
        "UpdateSchemaBundle",
        "bigtableadmin",
        lambda g, b, q: {
            "schemaBundle": {**b, "name": T.format(**g) + "/schemaBundles/" + g["s"]},
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        P + "/tables/(?P<t>[^/:]+)/schemaBundles/(?P<s>[^/:]+)",
        "DeleteSchemaBundle",
        "bigtableadmin",
        lambda g, b, q: {"name": T.format(**g) + "/schemaBundles/" + g["s"]},
    ),
    (
        "POST",
        P + "/logicalViews",
        "CreateLogicalView",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": INST.format(**g),
            "logicalViewId": q.get("logicalViewId", ""),
            "logicalView": b,
        },
    ),
    (
        "GET",
        P + "/logicalViews",
        "ListLogicalViews",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": INST.format(**g),
            "pageSize": q.get("pageSize", 0),
            "pageToken": q.get("pageToken", ""),
        },
    ),
    (
        "GET",
        P + "/logicalViews/(?P<v>[^/:]+)",
        "GetLogicalView",
        "bigtableadmin",
        lambda g, b, q: {"name": INST.format(**g) + "/logicalViews/" + g["v"]},
    ),
    (
        "PATCH",
        P + "/logicalViews/(?P<v>[^/:]+)",
        "UpdateLogicalView",
        "bigtableadmin",
        lambda g, b, q: {
            "logicalView": {**b, "name": INST.format(**g) + "/logicalViews/" + g["v"]},
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        P + "/logicalViews/(?P<v>[^/:]+)",
        "DeleteLogicalView",
        "bigtableadmin",
        lambda g, b, q: {"name": INST.format(**g) + "/logicalViews/" + g["v"]},
    ),
    (
        "POST",
        P + "/materializedViews",
        "CreateMaterializedView",
        "bigtableadmin",
        lambda g, b, q: {
            "parent": INST.format(**g),
            "materializedViewId": q.get("materializedViewId", ""),
            "materializedView": b,
        },
    ),
    (
        "GET",
        P + "/materializedViews",
        "ListMaterializedViews",
        "bigtableadmin",
        lambda g, b, q: {"parent": INST.format(**g)},
    ),
    (
        "GET",
        P + "/materializedViews/(?P<v>[^/:]+)",
        "GetMaterializedView",
        "bigtableadmin",
        lambda g, b, q: {"name": INST.format(**g) + "/materializedViews/" + g["v"]},
    ),
    (
        "PATCH",
        P + "/materializedViews/(?P<v>[^/:]+)",
        "UpdateMaterializedView",
        "bigtableadmin",
        lambda g, b, q: {
            "materializedView": {**b, "name": INST.format(**g) + "/materializedViews/" + g["v"]}
        },
    ),
    (
        "DELETE",
        P + "/materializedViews/(?P<v>[^/:]+)",
        "DeleteMaterializedView",
        "bigtableadmin",
        lambda g, b, q: {"name": INST.format(**g) + "/materializedViews/" + g["v"]},
    ),
]


def _bigtable(method: str, rest: str, query: dict[str, Any], body: dict[str, Any]) -> Route:
    """`rest` is the path after /v2/, with its verb."""
    for http, pattern, name, service, build in BIGTABLE_ROUTES:
        if http != method:
            continue
        found = re.fullmatch(pattern, rest)
        if found is not None:
            groups = {key: value for key, value in found.groupdict().items() if value}
            return Route(service, name, build(groups, body, query))
    raise _unknown()


def parse(http_method: str, raw_path: str, query_string: str, raw_body: bytes) -> Route:
    """The service, the gRPC method and the request for one REST call."""
    path = unquote(raw_path)
    query = _query(query_string)
    body = _body(raw_body)
    # The door takes only /v1/ and /v2/ paths (see matches), so the rest is the Bigtable one.
    if path.startswith("/v1/"):
        return _firestore(http_method, path[len("/v1/") :], query, body)
    return _bigtable(http_method, path[len("/v2/") :], query, body)


async def answer(call: Call) -> Response:
    """Answers one REST call: refused when the data calls are off, then signed in, then run."""
    route = parse(
        call.request.method,
        call.request.raw_path,
        call.request.query,
        call.request.body,
    )
    if not load_settings().google_data_enabled:
        raise OFF
    scope = await _scope(call, await auth.google_caller(call, route.service))
    # A key reaches Firestore or Bigtable only with its own prefix for it, so a key made for
    # another service (say, Secret Manager) is refused here, not answered with every name.
    own = scope.firestore_prefix if route.service == "firestore" else scope.bigtable_prefix
    if own is None:
        raise n.denied(f"This key has no name prefix for {route.service}: add it to the key.")
    if route.service == "firestore":
        result = await firestore.unary(call, scope, route.method, route.request)
    else:
        result = await bigtable.unary(call, scope, route.method, route.request)
    return Response(json.dumps(result), 200, media_type="application/json")


async def _scope(call: Call, caller: Caller) -> Scope:
    """The key's own prefixes. They are read from the key's settings, never from the request."""
    key = await call.session.get(CloudKey, caller.key_id)
    return scope_of(caller.key_id, key.settings if key is not None else None)


async def sweep(session: Any, now: Any) -> None:
    """The background step of the Google data calls: the TTL deletes of Firestore and the expiry
    of Bigtable snapshots and backups. Run once per round of the server's loop, in its
    transaction."""
    await fs_indexes.sweep(session, now)
    await fs_backup.sweep(session, now)
    await bt_copies.sweep(session, now)
    await bt_admin.sweep_tables(session, now)
    await bt_changes.sweep(session, now)


async def caller_scope(call: Call, caller: Caller) -> Scope:
    """The scope of a signed-in caller, for the gRPC server's streams (Listen and Write)."""
    return await _scope(call, caller)

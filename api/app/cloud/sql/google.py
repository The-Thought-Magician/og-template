"""Google Cloud SQL and Memorystore, on the server's one port.

The address decides the service. Cloud SQL is `/sql/v1beta4/...`. Memorystore instances are
`/v1/projects/P/locations/L/instances...`, which Secret Manager also uses for its own paths, so only
the `instances` part is claimed here: the server must call `claims` before the secrets calls.
Memorystore's operations are named `operation-<32 hex digits>`, which Secret Manager never makes, so
those names are claimed too. The locations calls and the list of operations are shared with Secret
Manager: `serve` answers them only for a key with a SQL prefix and gives None for any other call,
and the server then lets the secrets code answer.

The REST form only. The official clients are told `transport="rest"`, because gRPC is not served.
A call this server does not have is refused with that cloud's own error and a plain sentence.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.sql import google_memorystore as memorystore
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_sql as sql
from app.cloud.sql import google_sql_backups as backups
from app.cloud.sql import google_sql_users as users
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
SQL_PREFIX = "/sql/v1beta4/"
MEM_PREFIX = "/v1/"
MEMORYSTORE = re.compile(
    r"/v1/projects/[^/]+/locations/[^/]+/(instances(/|:|$)|operations/operation-[0-9a-f]{32}(:cancel)?$)"
)
SHARED = re.compile(r"/v1/projects/[^/]+/locations(/[^/]+(/operations)?)?$")
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
Handler = Callable[[Call, auth.Caller, paths.Route], Awaitable[dict[str, Any]]]

# Google's gRPC status names, as Cloud SQL's error reasons.
REASONS = {
    "NOT_FOUND": "notFound",
    "ALREADY_EXISTS": "conflict",
    "PERMISSION_DENIED": "forbidden",
    "INVALID_ARGUMENT": "invalid",
    "FAILED_PRECONDITION": "failedPrecondition",
    "UNIMPLEMENTED": "notImplemented",
    "RESOURCE_EXHAUSTED": "rateLimitExceeded",
    "UNAVAILABLE": "backendError",
    "UNAUTHENTICATED": "authError",
}

SQL_HANDLERS: dict[str, Handler] = {
    **sql.HANDLERS,
    **users.HANDLERS,
    **backups.HANDLERS,
}
SQL_NOT_BUILT: dict[str, str] = {
    "POST projects/*/instances/*/clone": "Cloning an instance",
    "POST projects/*/instances/*/failover": "Failover to a second machine",
    "POST projects/*/instances/*/switchover": "Switchover",
    "POST projects/*/instances/*/demote": "Replicas",
    "POST projects/*/instances/*/demoteMaster": "Replicas",
    "POST projects/*/instances/*/promoteReplica": "Replicas",
    "POST projects/*/instances/*/stopReplica": "Replicas",
    "POST projects/*/instances/*/startReplica": "Replicas",
    "POST projects/*/instances/*/export": "Export to Cloud Storage",
    "POST projects/*/instances/*/import": "Import from Cloud Storage",
    "POST projects/*/instances/*/executeSql": "Running SQL through the API",
    "POST projects/*/instances/*/executeSqlReadOnly": "Running SQL through the API",
    "POST projects/*/instances/*:pointInTimeRestore": "Point-in-time restore",
    "POST projects/*/instances/*:generateEphemeralCert": "Client certificates",
    "POST projects/*/instances/*/createEphemeral": "Client certificates",
    "GET projects/*/instances/*/sslCerts": "Client certificates",
    "POST projects/*/instances/*/sslCerts": "Client certificates",
    "GET projects/*/instances/*/sslCerts/*": "Client certificates",
    "DELETE projects/*/instances/*/sslCerts/*": "Client certificates",
    "GET projects/*/instances/*/listServerCas": "Our own certificate authority",
    "POST projects/*/instances/*/addServerCa": "Our own certificate authority",
    "POST projects/*/instances/*/rotateServerCa": "Our own certificate authority",
    "POST projects/*/instances/*/rotateServerCertificate": "Our own certificate authority",
    "POST projects/*/instances/*/rescheduleMaintenance": "Maintenance windows",
    "POST projects/*/instances/*/performDiskShrink": "Disk shrinking",
    "POST projects/*/instances/*/preCheckMajorVersionUpgrade": "Major version upgrades",
    "POST projects/*/instances/*/reencrypt": "Re-encryption with a customer key",
}
MEM_HANDLERS: dict[str, Handler] = dict(memorystore.HANDLERS)
MEM_NOT_BUILT: dict[str, str] = {
    "POST projects/*/locations/*/instances/*:backup": "Memorystore backups",
    "POST projects/*/locations/*/instances/*:export": "Memorystore exports",
    "POST projects/*/locations/*/instances/*:rescheduleMaintenance": "Maintenance windows",
    "POST projects/*/locations/*/instances/*:startMigration": "Migrations",
    "POST projects/*/locations/*/instances/*:finishMigration": "Migrations",
    "GET projects/*/locations/*/instances/*/certificateAuthority": "Our own certificate authority",
    "GET projects/*/locations/*/instances/*/tokenAuthUsers": "Token authentication",
    "POST projects/*/locations/*/instances/*/tokenAuthUsers": "Token authentication",
    "GET projects/*/locations/*/instances/*/tokenAuthUsers/*": "Token authentication",
    "DELETE projects/*/locations/*/instances/*/tokenAuthUsers/*": "Token authentication",
    "POST projects/*/locations/*/instances/*:addTokenAuthUser": "Token authentication",
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a call of Cloud SQL or Memorystore. Checked before the secrets. The
    shared addresses are claimed for every Host that names no API, and answered by Memorystore only
    when the Host names it (see _shared)."""
    if raw_path.startswith(SQL_PREFIX):
        return google_hosts.only(headers, "sqladmin")
    if MEMORYSTORE.match(raw_path) is not None or SHARED.match(raw_path) is not None:
        return google_hosts.only(headers, "redis")
    return False


def _missing(key: str, not_built: Mapping[str, str]) -> Refused:
    if key in not_built:
        return Refused(
            "UNIMPLEMENTED",
            f"{not_built[key]} is not built on one machine.",
            501,
        )
    return Refused("NOT_FOUND", "This address is not one of this server's calls.", 404)


async def _sql(call: Call) -> Response:
    caller = await auth.google_caller(call, api="sqladmin")
    route = paths.parse(call.request, SQL_PREFIX)
    key = f"{route.method} {route.shape}"
    handler = SQL_HANDLERS.get(key)
    if handler is None:
        raise _missing(key, SQL_NOT_BUILT)
    result = await handler(call, caller, route)
    return Response(json.dumps(result), 200, media_type="application/json")


async def _memorystore(call: Call) -> Response:
    caller = await auth.google_caller(call, api="redis")
    route = paths.parse(call.request, MEM_PREFIX)
    key = f"{route.method} {route.shape}"
    handler = MEM_HANDLERS.get(key)
    if handler is None:
        raise _missing(key, MEM_NOT_BUILT)
    result = await handler(call, caller, route)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str, cloud_sql: bool) -> Response:
    """Cloud SQL's error object for its paths, and Google's standard object for Memorystore."""
    if cloud_sql:
        reason = REASONS.get(refused.code, "backendError")
        error: dict[str, Any] = {
            "code": refused.status,
            "message": refused.message,
            "errors": [{"message": refused.message, "domain": "global", "reason": reason}],
        }
    else:
        error = {"code": refused.status, "message": refused.message, "status": refused.code}
    return Response(json.dumps({"error": error}), refused.status, media_type="application/json")


async def _shared(call: Call) -> Response | None:
    """A shared path is Memorystore's only when the Host names it. Any other call gives None, so
    the secrets code answers it (Secret Manager has the same addresses)."""
    if google_hosts.named(call.request.headers) != "redis":
        return None
    return await _memorystore(call)


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response | None:
    """Answers one call of Cloud SQL or Memorystore, in that cloud's shape. For a shared path it
    gives None when the call is not Memorystore's, and the server lets the secrets code answer."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    cloud_sql = raw_path.startswith(SQL_PREFIX)
    shared = not cloud_sql and SHARED.match(raw_path) is not None
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=http.scope["query_string"].decode("latin-1"),
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC))
            if shared:
                return await _shared(call)
            return await (_sql(call) if cloud_sql else _memorystore(call))
    except Refused as refused:
        return render(refused, request_id, cloud_sql)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id, cloud_sql)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("sql call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id, cloud_sql)

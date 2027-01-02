"""Oracle Cloud's Autonomous Database and OCI Cache calls, at the addresses of the official SDK.

The address decides the operation: `/20160918/` is Autonomous Database (and the work requests that
go with it), and `/20220315/` is OCI Cache. Each route is a method, a pattern with `{name}` parts,
and
a handler. A route that this server cannot do is still listed, so it is refused with Oracle's error
and a sentence, and not answered as a missing address. The routes are tried in order, so a refused
path that looks like an identifier (`/wallet`) is listed before the route that takes an identifier.
Every call is signed the way the SDK signs it (`auth.oracle_caller`), and the part is off until
`ORACLE_SQL_ENABLED` is true.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.sql import oracle_autonomous as autonomous
from app.cloud.sql import oracle_backups as backups
from app.cloud.sql import oracle_cache as cache
from app.cloud.sql import oracle_cache_backups as cache_backups
from app.cloud.sql import oracle_cache_users as users
from app.cloud.sql import oracle_work as work
from app.cloud.sql.settings_oracle import sql_settings
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]

DATABASE = "/20160918"
CACHE = "/20220315"
# Under /20160918 only Autonomous Database's own resources are ours: the IAM users, groups and
# policies that share the version date are Oracle IAM's (app/cloud/identity).
DATABASE_RESOURCES = re.compile(
    r"/20160918/(autonomousDatabases|autonomousDatabaseBackups|autonomousDatabaseSoftwareImages"
    r"|workRequests)(/|:|$)"
)
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
ORACLE_ONLY = "That is an Oracle feature, and this server runs PostgreSQL for Autonomous Database."
WALLET = "Wallets are Oracle's client files, and this server has no Oracle engine."
CHANGE_REFUSED = "Changing a cache backup is not built on this server."
EXPORT_REFUSED = "Export to object storage is not built on this server."
DATAGUARD = "Data Guard and disaster recovery are not built on this server."
CLONES = "Clones and refreshable clones are not built on this server."
SAFE = "Data Safe, Database Management and Operations Insights are not built on this server."
KEYS = "Keys in a vault are not built on this server."
SAAS = "SaaS admin users are not built on this server."
ESTIMATE = "Cost estimates and resource pools are not built on this server."
MAINTENANCE = "Maintenance windows are not built on this server."
REPLICAS = "Replicas and switchover are not built on this server."
SUBSCRIPTION = "Subscriptions are not built on this server."

Handler = Callable[..., Awaitable[Response]]


@dataclass(frozen=True)
class Route:
    base: str
    method: str
    pattern: re.Pattern[str]
    handler: Handler


def _pattern(template: str) -> re.Pattern[str]:
    """`{name}` in the template is one path part, and every other character is itself."""
    regex = ""
    for part in re.split(r"(\{\w+\})", template):
        regex += "([^/]+)" if part.startswith("{") and part.endswith("}") else re.escape(part)
    return re.compile(regex)


def _refuse(sentence: str) -> Handler:
    async def refused(call: Call, caller: Caller, *args: str) -> Response:
        raise Refused("MethodNotImplemented", sentence, 501)

    return refused


def _route(base: str, method: str, template: str, handler: Handler) -> Route:
    return Route(base, method, _pattern(template), handler)


DB_REFUSED: tuple[tuple[str, str, str], ...] = (
    ("POST", "/autonomousDatabases/{id}/actions/generateWallet", WALLET),
    ("GET", "/autonomousDatabases/{id}/wallet", WALLET),
    ("PUT", "/autonomousDatabases/{id}/wallet", WALLET),
    ("GET", "/autonomousDatabases/wallet", WALLET),
    ("PUT", "/autonomousDatabases/wallet", WALLET),
    ("POST", "/autonomousDatabases/{id}/actions/switchover", DATAGUARD),
    ("POST", "/autonomousDatabases/{id}/actions/failover", DATAGUARD),
    ("PUT", "/autonomousDatabases/{id}/actions/changeDisasterRecoveryConfiguration", DATAGUARD),
    ("GET", "/autonomousDatabases/{id}/autonomousDatabaseDataguardAssociations", DATAGUARD),
    (
        "GET",
        "/autonomousDatabases/{id}/autonomousDatabaseDataguardAssociations/{assoc}",
        DATAGUARD,
    ),
    ("GET", "/autonomousDatabases/{id}/peers", DATAGUARD),
    ("POST", "/autonomousDatabases/{id}/actions/changeSubscription", SUBSCRIPTION),
    ("POST", "/autonomousDatabases/{id}/actions/configureAutonomousDatabaseVaultKey", KEYS),
    ("POST", "/autonomousDatabases/{id}/actions/rotateKey", KEYS),
    ("POST", "/autonomousDatabases/{id}/actions/configureSaasAdminUser", SAAS),
    ("POST", "/autonomousDatabases/{id}/actions/getSaasAdminUserStatus", SAAS),
    ("POST", "/autonomousDatabases/{id}/actions/registerDataSafe", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/deregisterDataSafe", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/enableDatabaseManagement", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/disableDatabaseManagement", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/enableOperationsInsights", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/disableOperationsInsights", SAFE),
    ("POST", "/autonomousDatabases/{id}/actions/importTransportableTablespace", ORACLE_ONLY),
    ("POST", "/autonomousDatabases/{id}/actions/shrink", ORACLE_ONLY),
    ("POST", "/autonomousDatabases/{id}/actions/refresh", CLONES),
    ("GET", "/autonomousDatabases/{id}/clones", CLONES),
    ("GET", "/autonomousDatabases/{id}/refreshableClones", CLONES),
    ("GET", "/autonomousDatabases/{id}/availableMaintenanceWindows", MAINTENANCE),
    ("GET", "/autonomousDatabases/{id}/estimateCostSavings", ESTIMATE),
    ("GET", "/autonomousDatabases/{id}/resourcePoolMembers", ESTIMATE),
    ("POST", "/autonomousDatabases/actions/listResourcePoolShapes", ESTIMATE),
    ("GET", "/autonomousDatabaseCharacterSets", ORACLE_ONLY),
    ("POST", "/autonomousDatabaseSoftwareImages", ORACLE_ONLY),
    ("GET", "/autonomousDatabaseSoftwareImages", ORACLE_ONLY),
    ("GET", "/autonomousDatabaseSoftwareImages/{id}", ORACLE_ONLY),
    ("PUT", "/autonomousDatabaseSoftwareImages/{id}", ORACLE_ONLY),
    ("DELETE", "/autonomousDatabaseSoftwareImages/{id}", ORACLE_ONLY),
    ("POST", "/autonomousDatabaseSoftwareImages/{id}/actions/changeCompartment", ORACLE_ONLY),
)
DB_WORK: tuple[tuple[str, str, Handler], ...] = (
    ("GET", "/workRequests", work.list_work_requests),
    ("GET", "/workRequests/{id}", work.get_work_request),
    ("GET", "/workRequests/{id}/logs", work.work_logs),
    ("GET", "/workRequests/{id}/errors", work.work_errors),
    ("DELETE", "/workRequests/{id}", work.cancel_work_request),
)
DB_ROUTES: tuple[tuple[str, str, Handler], ...] = (
    ("POST", "/autonomousDatabases", autonomous.create_database),
    ("GET", "/autonomousDatabases", autonomous.list_databases),
    ("GET", "/autonomousDatabases/{id}", autonomous.get_database),
    ("PUT", "/autonomousDatabases/{id}", autonomous.update_database),
    ("DELETE", "/autonomousDatabases/{id}", autonomous.delete_database),
    ("POST", "/autonomousDatabases/{id}/actions/start", autonomous.start_database),
    ("POST", "/autonomousDatabases/{id}/actions/stop", autonomous.stop_database),
    ("POST", "/autonomousDatabases/{id}/actions/restart", autonomous.restart_database),
    ("POST", "/autonomousDatabases/{id}/actions/changeCompartment", autonomous.change_compartment),
    ("POST", "/autonomousDatabases/{id}/actions/restore", backups.restore_database),
    ("POST", "/autonomousDatabaseBackups", backups.create_backup),
    ("GET", "/autonomousDatabaseBackups", backups.list_backups),
    ("GET", "/autonomousDatabaseBackups/{id}", backups.get_backup),
    ("PUT", "/autonomousDatabaseBackups/{id}", backups.update_backup),
    ("DELETE", "/autonomousDatabaseBackups/{id}", backups.delete_backup),
)

CACHE_REFUSED: tuple[tuple[str, str, str], ...] = (
    ("PUT", "/ociCacheBackups/{id}", CHANGE_REFUSED),
    ("POST", "/ociCacheBackups/{id}/actions/changeCompartment", CHANGE_REFUSED),
    ("POST", "/ociCacheBackups/{id}/actions/exportToObjectStorage", EXPORT_REFUSED),
    ("POST", "/redisClusters/{id}/actions/convertToSecondaryCluster", REPLICAS),
    ("POST", "/redisClusters/{id}/actions/convertToStandaloneCluster", REPLICAS),
    ("POST", "/redisClusters/{id}/actions/switchover", REPLICAS),
)
CACHE_ROUTES: tuple[tuple[str, str, Handler], ...] = (
    ("POST", "/ociCacheBackups", cache_backups.create_backup),
    ("GET", "/ociCacheBackups", cache_backups.list_backups),
    ("GET", "/ociCacheBackups/{id}", cache_backups.get_backup),
    ("DELETE", "/ociCacheBackups/{id}", cache_backups.delete_backup),
    ("POST", "/redisClusters", cache.create_cluster),
    ("GET", "/redisClusters", cache.list_clusters),
    ("GET", "/redisClusters/{id}", cache.get_cluster),
    ("PUT", "/redisClusters/{id}", cache.update_cluster),
    ("DELETE", "/redisClusters/{id}", cache.delete_cluster),
    ("POST", "/redisClusters/{id}/actions/changeCompartment", cache.change_cluster_compartment),
    ("GET", "/redisClusters/{id}/nodes", cache.list_nodes),
    ("POST", "/redisClusters/{id}/actions/attachOciCacheUsers", cache.attach_users),
    ("POST", "/redisClusters/{id}/actions/detachOciCacheUsers", cache.detach_users),
    ("POST", "/redisClusters/{id}/actions/getOciCacheUsers", cache.list_attached_users),
    ("POST", "/ociCacheUsers", users.create_user),
    ("GET", "/ociCacheUsers", users.list_users),
    ("GET", "/ociCacheUsers/{id}", users.get_user),
    ("PUT", "/ociCacheUsers/{id}", users.update_user),
    ("DELETE", "/ociCacheUsers/{id}", users.delete_user),
    ("POST", "/ociCacheUsers/{id}/actions/changeCompartment", users.change_user_compartment),
    ("POST", "/ociCacheUsers/{id}/actions/getRedisClusters", users.list_user_clusters),
    ("POST", "/ociCacheConfigSets", users.create_config_set),
    ("GET", "/ociCacheConfigSets", users.list_config_sets),
    ("GET", "/ociCacheConfigSets/{id}", users.get_config_set),
    ("PUT", "/ociCacheConfigSets/{id}", users.update_config_set),
    ("DELETE", "/ociCacheConfigSets/{id}", users.delete_config_set),
    (
        "POST",
        "/ociCacheConfigSets/{id}/actions/changeCompartment",
        users.change_config_set_compartment,
    ),
    (
        "POST",
        "/ociCacheConfigSets/{id}/actions/listAssociatedOciCacheClusters",
        users.list_config_set_clusters,
    ),
    ("GET", "/ociCacheDefaultConfigSets", users.list_default_config_sets),
    ("GET", "/ociCacheDefaultConfigSets/{id}", users.get_default_config_set),
    ("GET", "/ociCacheEngineOptions", users.list_engine_options),
    ("GET", "/workRequests", work.list_work_requests),
    ("GET", "/workRequests/{id}", work.get_work_request),
    ("GET", "/workRequests/{id}/logs", work.work_logs),
    ("GET", "/workRequests/{id}/errors", work.work_errors),
    ("DELETE", "/workRequests/{id}", work.cancel_work_request),
)

# Refused routes come first, so a path like `/wallet` is refused, not taken as an identifier.
ROUTES: tuple[Route, ...] = (
    tuple(
        _route(DATABASE, method, path, _refuse(sentence)) for method, path, sentence in DB_REFUSED
    )
    + tuple(
        _route(DATABASE, method, path, handler) for method, path, handler in DB_ROUTES + DB_WORK
    )
    + tuple(
        _route(CACHE, method, path, _refuse(sentence)) for method, path, sentence in CACHE_REFUSED
    )
    + tuple(_route(CACHE, method, path, handler) for method, path, handler in CACHE_ROUTES)
)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return DATABASE_RESOURCES.match(raw_path) is not None or raw_path.startswith(f"{CACHE}/")


def _split(raw_path: str) -> tuple[str, str]:
    """The API base (`/20160918`) and the rest of the path, still as sent."""
    _, _, after = raw_path.partition("/")
    base, _, rest = after.partition("/")
    return f"/{base}", f"/{rest}"


def _match(base: str, method: str, rest: str) -> tuple[Handler, tuple[str, ...]]:
    seen = False
    for route in ROUTES:
        if route.base != base:
            continue
        found = route.pattern.fullmatch(rest)
        if found is None:
            continue
        seen = True
        if route.method == method:
            return route.handler, tuple(unquote(value) for value in found.groups())
    if seen:
        raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)
    raise Refused("NotFound", "There is no operation at that path.", 404)


async def answer(call: Call) -> Response:
    if not sql_settings().oracle_sql_enabled:
        raise Refused(
            "ServiceUnavailable",
            "The SQL service is off on this server, because ORACLE_SQL_ENABLED is not true.",
            503,
        )
    caller = await auth.oracle_caller(call)
    base, rest = _split(call.request.raw_path)
    handler, args = _match(base, call.request.method, rest)
    return await handler(call, caller, *args)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response:
    """Answers one call of Oracle's SQL part in one transaction, in the cloud's shape."""
    raw_path = http.scope["raw_path"].decode("latin-1")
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
            return await answer(Call(request, session, settings, datetime.now(UTC)))
    except Refused as refused:
        return render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("sql call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id)

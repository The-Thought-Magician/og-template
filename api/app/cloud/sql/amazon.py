"""Amazon RDS and ElastiCache: the management calls, in their query shape, on one port.

Both clouds take a form post to `/`. The signature's credential scope tells them apart:
`.../rds/aws4_request` is RDS and `.../elasticache/aws4_request` is ElastiCache. Each call runs
in one transaction: it is committed when it answers and undone when it refuses. An action the
server does not run is refused with the cloud's own error name and a plain sentence.

The operations are in amazon_rds.py, amazon_rds_snaps.py, amazon_groups.py, amazon_cache.py,
amazon_cache_snaps.py and amazon_tags.py. What a container does is in amazon_runs.py.
"""

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.sql import (
    amazon_cache,
    amazon_cache_snaps,
    amazon_groups,
    amazon_rds,
    amazon_rds_snaps,
    amazon_tags,
)
from app.cloud.sql.amazon_common import Ask
from app.cloud.sql.amazon_known import KNOWN
from app.cloud.sql.amazon_query import decode
from app.cloud.sql.amazon_xml import (
    ELASTICACHE_NAMESPACE,
    RDS_NAMESPACE,
    error_xml,
    result_xml,
    xml_response,
)
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
Handler = Callable[[Ask], Awaitable[dict[str, Any] | None]]
SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/(rds|elasticache)/aws4_request")
NAMESPACE = {"rds": RDS_NAMESPACE, "elasticache": ELASTICACHE_NAMESPACE}
SERVICE_NAME = {"rds": "RDS", "elasticache": "ElastiCache"}
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameterValue", "A value holds a character that cannot be stored.", 400)
# Two calls took one name at the same time; the database kept the first and refuses the second.
TAKEN_AT_ONCE = Refused(
    "InvalidParameterCombination",
    "Another call took this name at the same time. Choose another name or try again.",
    400,
)

OPERATIONS: dict[str, dict[str, Handler]] = {
    "rds": {
        "CreateDBInstance": amazon_rds.create_db_instance,
        "DescribeDBInstances": amazon_rds.describe_db_instances,
        "DeleteDBInstance": amazon_rds.delete_db_instance,
        "ModifyDBInstance": amazon_rds.modify_db_instance,
        "StartDBInstance": amazon_rds.start_db_instance,
        "StopDBInstance": amazon_rds.stop_db_instance,
        "RebootDBInstance": amazon_rds.reboot_db_instance,
        "RestoreDBInstanceFromDBSnapshot": amazon_rds.restore_db_instance,
        "CreateDBSnapshot": amazon_rds_snaps.create_db_snapshot,
        "DescribeDBSnapshots": amazon_rds_snaps.describe_db_snapshots,
        "DeleteDBSnapshot": amazon_rds_snaps.delete_db_snapshot,
        "CreateDBParameterGroup": lambda ask: amazon_groups.create_group(ask, "rds"),
        "DescribeDBParameterGroups": lambda ask: amazon_groups.describe_groups(ask, "rds"),
        "DescribeDBParameters": lambda ask: amazon_groups.describe_parameters(ask, "rds"),
        "ModifyDBParameterGroup": lambda ask: amazon_groups.modify_group(ask, "rds"),
        "ResetDBParameterGroup": lambda ask: amazon_groups.reset_group(ask, "rds"),
        "DeleteDBParameterGroup": lambda ask: amazon_groups.delete_group(ask, "rds"),
        "DescribeDBEngineVersions": lambda ask: amazon_groups.engine_versions(ask, "rds"),
        "AddTagsToResource": amazon_tags.add_tags,
        "RemoveTagsFromResource": amazon_tags.remove_tags,
        "ListTagsForResource": amazon_tags.list_tags,
    },
    "elasticache": {
        "CreateCacheCluster": amazon_cache.create_cache_cluster,
        "DescribeCacheClusters": amazon_cache.describe_cache_clusters,
        "DeleteCacheCluster": amazon_cache.delete_cache_cluster,
        "ModifyCacheCluster": amazon_cache.modify_cache_cluster,
        "RebootCacheCluster": amazon_cache.reboot_cache_cluster,
        "CreateSnapshot": amazon_cache_snaps.create_snapshot,
        "DescribeSnapshots": amazon_cache_snaps.describe_snapshots,
        "DeleteSnapshot": amazon_cache_snaps.delete_snapshot,
        "CreateCacheParameterGroup": lambda ask: amazon_groups.create_group(ask, "elasticache"),
        "DescribeCacheParameterGroups": lambda ask: amazon_groups.describe_groups(
            ask, "elasticache"
        ),
        "DescribeCacheParameters": lambda ask: amazon_groups.describe_parameters(
            ask, "elasticache"
        ),
        "ModifyCacheParameterGroup": lambda ask: amazon_groups.modify_group(ask, "elasticache"),
        "ResetCacheParameterGroup": lambda ask: amazon_groups.reset_group(ask, "elasticache"),
        "DeleteCacheParameterGroup": lambda ask: amazon_groups.delete_group(ask, "elasticache"),
        "DescribeCacheEngineVersions": lambda ask: amazon_groups.engine_versions(
            ask, "elasticache"
        ),
        "AddTagsToResource": amazon_tags.add_tags,
        "RemoveTagsFromResource": amazon_tags.remove_tags,
        "ListTagsForResource": amazon_tags.list_tags,
    },
}


def service_of(raw_path: str, headers: Mapping[str, str]) -> str | None:
    """`rds` or `elasticache` when the request is one of these calls, else None."""
    if raw_path != "/":
        return None
    found = SCOPE.search(headers.get("authorization", ""))
    return found.group(1) if found else None


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is an RDS or ElastiCache call: the signature's scope names the
    service."""
    return service_of(raw_path, headers) is not None


def _unknown(service: str, action: str) -> Refused:
    if action in KNOWN[service]:
        return Refused(
            "UnsupportedOperation",
            f"This server does not run {SERVICE_NAME[service]} {action}; "
            "the plain calls for this kind of resource are the ones it runs.",
            400,
        )
    return Refused("InvalidAction", f"{action} is not an action of {SERVICE_NAME[service]}.", 400)


async def answer(call: Call, service: str) -> Response:
    request = call.request
    caller = await auth.amazon_caller(call, service)  # raises Refused when the signature is wrong
    action, params = decode(request.body.decode("latin-1"))
    handler = OPERATIONS[service].get(action)
    if handler is None:
        raise _unknown(service, action)
    result = await handler(Ask(call, caller, params, service))
    body = result_xml(NAMESPACE[service], action, result, request.request_id)
    return xml_response(body)


def render(refused: Refused, request_id: str, service: str = "rds") -> Response:
    return xml_response(error_xml(NAMESPACE[service], refused, request_id), refused.status)


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response:
    """Answers one RDS or ElastiCache call. The caller checks `claims` first."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    service = service_of(raw_path, http.headers)
    if service is None:
        raise ValueError("serve is only for RDS and ElastiCache calls; check claims first.")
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
            return await answer(Call(request, session, settings, datetime.now(UTC)), service)
    except Refused as refused:
        return render(refused, request_id, service)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id, service)
    except IntegrityError:
        return render(TAKEN_AT_ONCE, request_id, service)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("sql call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id, service)

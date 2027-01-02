"""The Azure part of the SQL service: Azure Resource Manager calls for Azure Database for PostgreSQL
(`Microsoft.DBforPostgreSQL`), Azure Cache for Redis (`Microsoft.Cache/redis`, served by Valkey)
and Azure Managed Redis (`Microsoft.Cache/redisEnterprise`).

The address decides the service, so `matches` is exact: only the Postgres and Cache namespaces
are claimed here. A call that this part claims and cannot run is refused in Azure's own error
body, never dropped. The part is off unless SQL_AZURE_ENABLED is true.

Handler interface, as the other cloud parts have it:

- `matches(raw_path, headers) -> bool`: is this one of the calls of this part.
- `async answer(call) -> Response`: checks the bearer token, the api-version and the name prefix,
  then does the call in `call.session`, one transaction. Raises `Refused` to refuse.
- `render(refused, request_id) -> Response`: Azure's error body.
- `serve(...)`: the server's entry point, which runs `answer` in one transaction.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_postgres, azure_redis, azure_redis_enterprise
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidRequestContent", "A value holds a character that cannot be stored.")


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the address is a management address of Postgres or Cache. Other namespaces are
    other parts' calls."""
    return arm.parse(raw_path) is not None


async def answer(call: Call) -> Response:
    engine.enabled_settings()  # raises Refused when the part is off
    target = arm.parse(call.request.raw_path)
    if target is None:
        raise Refused("InvalidUri", "The address names no Azure SQL resource.", 400)
    caller = await arm.caller_of(call)
    arm.check_version(call, target)
    if target.namespace == arm.POSTGRES:
        return await azure_postgres.route(call, caller, target)
    family = target.pairs[0][0] if target.pairs else (target.tail or "")
    if family.lower() == azure_redis_enterprise.CLUSTER_TYPE.lower():
        return await azure_redis_enterprise.route(call, caller, target)
    return await azure_redis.route(call, caller, target)


def render(refused: Refused, request_id: str) -> Response:
    return arm.render(refused, request_id)


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response:
    """Answers one call in one transaction. The container calls are not part of the transaction:
    a refusal after a container change leaves the container changed (see docs)."""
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

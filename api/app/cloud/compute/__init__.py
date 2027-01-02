"""Compute of the new cloud services: functions, containers, image registries and build pipelines.

The request decides the part, as for topics and secrets. Each cloud's part is a module here with
`matches(raw_path, query, headers)`, `answer(call)`, `render(refused, request_id)`, `INTERNAL` and
`STORE`. The image registries are dispatched by `registry_serve`, because the OCI data plane is
shared
by ECR, Artifact Registry and OCIR.

Order matters. Google's Cloud Run and Cloud Functions paths sit under `/v2/projects/*/locations/*`,
which the Cloud Tasks part of topics also claims, so the server asks this package first.
Amazon's EC2 calls are claimed by their Authorization scope, which SNS and SQS never use.

Every call finishes in its own transaction. The background work (the build runners, the Lambda
worker and the event source poller) is started by `running.start` when the server starts, and each
of it is off unless its switch is on.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from types import ModuleType

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.compute import (  # noqa: F401 - importing them registers the tables on Base
    amazon_containers,
    amazon_containers_ec2,
    amazon_function_urls_serve,
    amazon_functions,
    amazon_functions_builds,
    azure_containers_route,
    azure_functions,
    azure_pipelines,
    azure_registry,
    google_containers,
    google_functions,
    google_gen1_calls,
    google_vms,
    oracle_containers,
    oracle_devops,
    oracle_functions,
    oracle_registry,
    oracle_vms,
    registry_serve,
    tables_amazon_async,
    tables_amazon_containers,
    tables_amazon_lambda,
    tables_azure,
    tables_azure_containers,
    tables_azure_pipelines,
    tables_azure_registry,
    tables_azure_registry_runs,
    tables_azure_vms,
    tables_compute,
    tables_google_containers,
    tables_google_functions,
    tables_google_gen1,
    tables_google_triggers,
    tables_google_vms,
    tables_oracle_containers,
    tables_oracle_devops,
    tables_oracle_functions,
    tables_oracle_vms,
    tables_registry,
)
from app.cloud.topics.waiting import Watch
from app.config import Settings

log = logging.getLogger("app.cloud")

# The parts that answer one call each. The image registries are dispatched by `registry_serve`.
PARTS: tuple[ModuleType, ...] = (
    google_containers,
    google_functions,
    amazon_containers,
    amazon_containers_ec2,
    amazon_functions,
    amazon_function_urls_serve,
    amazon_functions_builds,
    azure_functions,
    azure_containers_route,
    oracle_functions,
    oracle_containers,
    azure_pipelines,
    oracle_devops,
    google_vms,
    # Oracle's image registry and its machines both live under /20160918/: the registry claims its
    # own path first, and the machines claim the rest of that prefix.
    oracle_registry,
    oracle_vms,
    azure_registry,
)


def _part(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((part for part in PARTS if part.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a compute call of one of the clouds, or an image registry call."""
    return (
        registry_serve.claims(raw_path, query, headers)
        or _part(raw_path, query, headers) is not None
    )


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    watch: Watch | None = None,
) -> Response | None:
    """Answers one compute call in the shape of the cloud it belongs to, in one transaction. Gives
    None for an operation of our own region with no Host that names an API: the secrets part
    answers it."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    if registry_serve.claims(raw_path, query, http.headers):
        return await registry_serve.serve(http, request_id, sessions, settings, watch)
    part = _part(raw_path, query, http.headers)
    if part is None:
        raise ValueError("serve is only for compute calls; check claims first.")
    if part is google_functions and google_functions.defers_to_secrets(
        raw_path, http.headers, settings.cloud_region
    ):
        return None
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions, watch)
            answer = await part.answer(call)
        # A 1st gen call or webhook waits for its box outside the transaction, then answers.
        if isinstance(answer, google_gen1_calls.Pending):
            return await google_gen1_calls.finish(answer, sessions, request_id)
        return answer
    except Refused as refused:
        # The transaction is undone on a refusal, so a create or a delete leaves no row behind.
        return part.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return part.render(part.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("compute call failed: %s", type(error).__name__)
        return part.render(part.INTERNAL, request_id)

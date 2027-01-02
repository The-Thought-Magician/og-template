"""Invoke and InvokeAsync: a function is called with a payload and answers with its payload.

The call picks the version a qualifier names, checks its limits, and hands it to the runtime. A
DryRun checks only, and an Event call answers at once and runs in the background.
"""

from __future__ import annotations

import hashlib
import random

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute import amazon_async_queue as async_queue
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute import amazon_layers
from app.cloud.compute.amazon_async_queue import NO_QUALIFIER
from app.cloud.compute.amazon_functions_code import folder_key
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    check_key,
    function_ref,
    invalid,
    qualifier_or_none,
    refuse_feature,
    too_large,
)
from app.cloud.compute.amazon_functions_run import Target, box_key, get_runtime
from app.cloud.compute.tables_compute import CloudFunction, CloudFunctionAlias

MIB = 1024 * 1024
SYNC_PAYLOAD = 6 * MIB
ASYNC_PAYLOAD = 1 * MIB
KINDS = ("RequestResponse", "Event", "DryRun")
# Headers this machine cannot honour: each is refused rather than dropped.
REFUSED_HEADERS = {
    "x-amz-log-type": "Logs of a call in the answer",
    "x-amz-client-context": "The client context",
    "x-amz-durable-execution-name": "Durable executions",
    "x-amz-tenant-id": "Tenants of a multi-tenant function",
}
_rng = random.Random()


def refuse_headers(headers: dict[str, str]) -> None:
    for name, what in REFUSED_HEADERS.items():
        if name in headers and headers[name]:
            raise refuse_feature(what)


def pick_version(alias: CloudFunctionAlias, rng: random.Random) -> str:
    """With a routing weight, a share of the calls goes to the second version. Otherwise all go to
    the alias's version."""
    for version, weight in sorted(alias.routing.items()):
        if rng.random() < float(weight):
            return version
    return alias.version


async def resolve(
    ask: Ask, row: CloudFunction, qualifier: str | None, rng: random.Random
) -> store.View:
    """The view a call runs: an alias with routing weights may send the call to its second
    version."""
    session = ask.session
    region = ask.region
    settings = ask.settings
    if qualifier and not qualifier.isdigit() and qualifier != "$LATEST":
        alias = await store.get_alias(session, row, qualifier)
        if alias is not None and alias.routing:
            qualifier = pick_version(alias, rng)
    return await store.view_of(session, settings, region, row, qualifier)


def _identity(code_sha: str, layers: tuple[tuple[str, bytes], ...]) -> str:
    """The identity of a box's files: the code's hash, and the hashes of its layers in order. No
    layers keeps the code's hash."""
    if not layers:
        return code_sha
    return hashlib.sha256(
        ":".join([code_sha, *(sha for sha, _ in layers)]).encode("ascii")
    ).hexdigest()


def target_of(
    name: str,
    view: store.View,
    region: str,
    reserved: int | None,
    layers: tuple[tuple[str, bytes], ...] = (),
) -> Target:
    """What the runtime runs: the function's name, the view's code, layers and settings, and the
    reserved concurrency."""
    identity = _identity(view.sha256, layers)
    return Target(
        name=name,
        version=view.version,
        region=region,
        config=dict(view.config),
        sha256=identity,
        code=view.code,
        image_uri=view.config.get("image_uri"),
        reserved=reserved,
        files_key=folder_key(name, identity),
        box_key=box_key(name, identity, view.config),
        layers=tuple(data for _, data in layers),
    )


async def target_for(
    session: AsyncSession, name: str, view: store.View, region: str, reserved: int | None
) -> Target:
    """The target of a view, with its layers read from the database. Event mappings and function
    URLs use it too."""
    layers = await amazon_layers.load(session, view.config)
    return target_of(name, view, region, reserved, layers)


def _limits(kind: str, payload: bytes) -> None:
    """Lambda's payload limits: 6 MB for a call that waits, and 1 MB for one that does not."""
    limit = ASYNC_PAYLOAD if kind == "Event" else SYNC_PAYLOAD
    if len(payload) > limit:
        raise too_large(f"The payload is larger than {limit // MIB} MB.")


def _qualifier(ask: Ask, arn_qualifier: str | None) -> str | None:
    """The qualifier from the query, or from the ARN. Two different ones are refused."""
    query = qualifier_or_none(ask.query.get("Qualifier"))
    if query and arn_qualifier and query != arn_qualifier:
        raise invalid("The qualifier in the query and in the function name are different.")
    return query or arn_qualifier


async def invoke(ask: Ask) -> Reply:
    """Invoke: RequestResponse waits for the answer, Event answers 202 at once, DryRun answers 204
    after the checks."""
    refuse_headers({k.lower(): v for k, v in ask.headers.items()})
    region = ask.region
    name, arn_qualifier = function_ref(
        ask.path["FunctionName"], region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    kind = ask.headers.get("x-amz-invocation-type") or "RequestResponse"
    if kind not in KINDS:
        raise invalid("InvocationType is Event, RequestResponse or DryRun.")
    _limits(kind, ask.body)
    qualifier = _qualifier(ask, arn_qualifier)
    row = await store.need(ask.session, ask.settings, region, name)
    view = await resolve(ask, row, qualifier, _rng)
    if kind == "DryRun":
        return Reply(status=204, headers={"X-Amz-Executed-Version": view.version})
    if kind == "Event":
        # The call is queued, and the worker runs it with its retries, destinations and dead letter.
        get_runtime()
        await async_queue.enqueue(
            ask.session, name, qualifier or NO_QUALIFIER, view.version, ask.body, ask.now
        )
        return Reply(status=202, headers={"X-Amz-Executed-Version": view.version})
    target = await target_for(ask.session, name, view, region, row.reserved)
    timeout = int(view.config["timeout_s"])
    runtime = get_runtime()
    outcome = await runtime.invoke(target, ask.body, timeout)
    headers = {"X-Amz-Executed-Version": view.version}
    if outcome.function_error:
        headers["X-Amz-Function-Error"] = outcome.function_error
    return Reply(status=200, raw=outcome.payload, headers=headers)


async def invoke_async(ask: Ask) -> Reply:
    """InvokeAsync, the older asynchronous call: the same as an Event invocation, with the body as
    the payload."""
    refuse_headers({k.lower(): v for k, v in ask.headers.items()})
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    _limits("Event", ask.body)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    view = await resolve(ask, row, None, _rng)
    get_runtime()
    await async_queue.enqueue(ask.session, name, NO_QUALIFIER, view.version, ask.body, ask.now)
    return Reply(status=202)

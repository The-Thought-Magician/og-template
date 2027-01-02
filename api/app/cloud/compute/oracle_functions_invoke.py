"""Oracle Functions invoke: a container function runs on this machine through the container driver.

The function's image starts with its config as variables, bound to 127.0.0.1 on a free port. The
input is sent to it as an HTTP POST, and its answer is the call's answer. The container is stopped
and removed after each call, whatever the outcome.

Not confirmed by the SDK: the port the image listens on, and the HTTP form of the input and answer.
Both are set in settings_oracle_functions.py and named in docs/cloud/compute-oracle.md.
This call holds its database transaction while the function runs, so it is off by default.
"""

import asyncio
import contextlib
import random
import time

import httpx
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.tables_oracle_functions import OracleFunction
from app.cloud.containers.driver import ContainerDriver, Started
from app.cloud.containers.errors import ContainerError
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import ContainerSpec

# What one function may use of the host, whatever its memory: one processor, and a small disk.
FUNCTION_CPUS = 1.0
FUNCTION_PIDS = 128
FUNCTION_DISK_MB = 1024
POLL_S = 0.25
ACTIVE = "ACTIVE"


def require_containers() -> ContainerSettings:
    """A function runs in a container, so the container switch must be on. Checked before anything
    runs."""
    settings = ContainerSettings()
    if not settings.cloud_run_containers:
        raise shape.unbuilt(
            "Functions that run a container need CLOUD_RUN_CONTAINERS=true on this server."
        )
    return settings


async def invoke_function(call: Call, caller: Caller, function_id: str) -> Response:
    row = await rows.load_function(call, caller, function_id)
    headers = call.request.headers
    intent = headers.get("fn-intent")
    if intent is not None and intent not in shape.INVOKE_INTENTS:
        raise shape.invalid("fn-intent must be httprequest or cloudevent.")
    invoke_type = headers.get("fn-invoke-type", "sync")
    if invoke_type not in shape.INVOKE_TYPES:
        raise shape.invalid("fn-invoke-type must be sync or detached.")
    if row.lifecycle_state != ACTIVE:
        raise Refused("Conflict", "The function is not active, so it cannot run.", 409)
    if len(call.request.body) > shape.INVOKE_MAX_BYTES:
        raise Refused("RequestEntityTooLarge", "The input is larger than 6 MB.", 413)
    if invoke_type == "detached":
        raise shape.unbuilt(
            "Detached invocation is not built on this server; use fn-invoke-type sync."
        )
    if headers.get("is-dry-run") == "true":
        # A dry run checks the request and does not execute the function.
        return rows.empty(call, 200)
    containers = require_containers()
    return await _run(call, row, containers, intent)


async def _run(
    call: Call, row: OracleFunction, containers: ContainerSettings, intent: str | None
) -> Response:
    driver = ContainerDriver(containers)
    try:
        started = await _start(driver, row, containers)
        try:
            return await _answer(call, row, started, intent)
        finally:
            await _discard(driver, started)
    finally:
        await driver.aclose()


async def _start(
    driver: ContainerDriver, row: OracleFunction, containers: ContainerSettings
) -> Started:
    port = random.SystemRandom().randrange(
        containers.container_port_min, containers.container_port_max + 1
    )
    spec = ContainerSpec(
        name="fn" + row.id.rsplit(".", 1)[-1][:24],
        image=row.body["sourceDetails"]["image"],
        memory_mb=row.body["memoryInMBs"],
        cpus=min(FUNCTION_CPUS, containers.container_max_cpus),
        pids=min(FUNCTION_PIDS, containers.container_max_pids),
        disk_mb=min(FUNCTION_DISK_MB, containers.container_max_disk_mb),
        env=dict(row.body.get("config", {})),
        ports={rows.settings().oracle_functions_port: port},
    )
    try:
        return await driver.run(spec)
    except ContainerError as error:
        raise Refused(
            "ServiceUnavailable", f"The function's container could not start: {error}", 503
        ) from None


async def _discard(driver: ContainerDriver, started: Started) -> None:
    # Stopping and removing a container that is already gone is not an error for the caller.
    with contextlib.suppress(ContainerError):
        await driver.stop(started.id, grace_s=2)
    with contextlib.suppress(ContainerError):
        await driver.remove(started.id)


async def _answer(
    call: Call, row: OracleFunction, started: Started, intent: str | None
) -> Response:
    port = next(iter(started.ports.values()))
    timeout = float(row.body["timeoutInSeconds"])
    start_by = time.monotonic() + min(timeout, rows.settings().oracle_functions_start_wait_s)
    await _wait_for_port(port, start_by)
    send = {
        "content-type": call.request.headers.get("content-type", "application/octet-stream"),
        "fn-invoke-type": "sync",
    }
    if intent is not None:
        send["fn-intent"] = intent
    async with http_client(port, timeout) as client:
        try:
            reply = await _send(client, call.request.body, send, start_by)
        except httpx.TimeoutException:
            raise Refused(
                "GatewayTimeout", "The function did not finish within its timeout.", 504
            ) from None
        except httpx.HTTPError:
            raise Refused("BadGateway", "The function's container did not answer.", 502) from None
    answer_type = reply.headers.get("content-type", "application/octet-stream")
    return Response(
        reply.content,
        reply.status_code,
        headers={"opc-request-id": call.request.request_id, "content-type": answer_type},
    )


async def _send(
    client: httpx.AsyncClient, body: bytes, headers: dict[str, str], start_by: float
) -> httpx.Response:
    """Sends the input, and sends it again while the image is starting: Docker opens the port before
    the image listens on it, and resets what comes in until then. The container is new and is never
    restarted, so an image that did take the call and died is not there to take it twice."""
    while True:
        try:
            return await client.post("/", content=body, headers=headers)
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            if time.monotonic() >= start_by:
                raise
            await asyncio.sleep(POLL_S)


def http_client(port: int, timeout: float) -> httpx.AsyncClient:
    """The client to the container on this machine only. Tests replace it with a mock transport."""
    return httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=timeout)


async def _wait_for_port(port: int, deadline: float) -> None:
    """Waits until the image accepts a connection. It speaks no protocol to do so."""
    while True:
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            if time.monotonic() >= deadline:
                raise Refused(
                    "ServiceUnavailable",
                    "The function's container did not start listening in time.",
                    503,
                ) from None
            await asyncio.sleep(POLL_S)
            continue
        writer.close()
        await writer.wait_closed()
        return

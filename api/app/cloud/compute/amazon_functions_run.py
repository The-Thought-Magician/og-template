"""Runs a function in a container: one box per warm copy of its code, called over 127.0.0.1.

A box is the runtime's base image with the code copied in, started with the function's limits. It
answers invocations on the port the Lambda runtime interface uses. Boxes stay warm for a while, and
are removed when they are idle, when the function changes or is deleted, and at the server's stop.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute.amazon_functions_common import busy, invalid, refuse_feature
from app.cloud.compute.amazon_functions_config import image_base
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec
from app.cloud.containers.spec import LABEL_NAME

log = logging.getLogger("app.cloud")
# The port the Lambda runtime interface listens on inside the base image, and its invoke path.
RUNTIME_PORT = 8080
INVOKE_PATH = "/2015-03-31/functions/function/invocations"
# A Lambda vCPU is 1769 MB of memory. The box gets the share its memory buys, within the machine's
# limits.
MB_PER_CPU = 1769
BOX_PREFIX = "fn-"
PORT_TRIES = 5
POLL_SECONDS = 0.2
# Lambda's RequestResponse payload limit is 6 MB; the cloud's call body cap is 8 MB anyway.
MAX_SYNC_PAYLOAD = 6 * 1024 * 1024

Sleep = Callable[[float], Awaitable[object]]


@dataclass(frozen=True)
class Target:
    """What a box is made of: one function at one version, with the limits it was given."""

    name: str
    version: str
    region: str
    config: dict[str, Any]
    sha256: str
    code: bytes | None
    image_uri: str | None
    reserved: int | None
    # The build folder's key, from the function and its code.
    files_key: str
    # A short hash of the name, the code and the settings, so each setting change gets new boxes.
    box_key: str = ""
    # The zips of the layers, in order. They are unpacked into /opt, and their hashes are part of
    # `sha256`.
    layers: tuple[bytes, ...] = ()


@dataclass
class Box:
    ref: str
    name: str
    port: int
    key: str
    busy: bool = True
    used: float = 0.0
    # Set once the box has answered: until then the port may be open before the runtime listens.
    served: bool = False


@dataclass(frozen=True)
class Outcome:
    """One finished call: the payload and, when the function failed, the error the cloud reports."""

    payload: bytes
    function_error: str | None
    status: int = 200


def box_key(name: str, sha256: str, config: dict[str, Any]) -> str:
    text = json.dumps([name, sha256, config], sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


class Runtime:
    """The boxes of all functions on this machine, with the counts that limit how many run at
    once."""

    def __init__(
        self,
        driver: ContainerDriver,
        settings: ComputeSettings,
        files_dir: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        transport: httpx.AsyncBaseTransport | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.driver = driver
        self.settings = settings
        self.files_dir = Path(files_dir) if files_dir else None
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._http = httpx.AsyncClient(transport=transport)
        self._boxes: dict[str, list[Box]] = {}
        self._built: set[str] = set()
        self._active = 0
        self._per_name: dict[str, int] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def aclose(self) -> None:
        """Stops the background calls and removes every box. Called once, when the server stops."""
        for task in list(self._tasks):
            task.cancel()
        for key in list(self._boxes):
            await self._drop_key(key)
        await self._http.aclose()

    async def clean_stale(self) -> int:
        """Removes boxes that an earlier run of this server left behind, so they stop using the
        limits."""
        removed = 0
        for item in await self.driver.list_ours():
            if str(item["labels"].get(LABEL_NAME, "")).startswith(BOX_PREFIX):
                await self._remove(item["id"])
                removed += 1
        return removed

    async def invoke(self, target: Target, payload: bytes, timeout_s: int) -> Outcome:
        """One call, and its answer. Limits are checked before anything starts, so a refusal starts
        nothing."""
        if target.reserved is not None and self._per_name.get(target.name, 0) >= target.reserved:
            raise busy("Rate Exceeded.")
        if self._active >= self.settings.functions_max_concurrent:
            raise busy("This machine is running the most function calls it allows at once.")
        self._active += 1
        self._per_name[target.name] = self._per_name.get(target.name, 0) + 1
        try:
            return await self._call(target, payload, timeout_s)
        finally:
            self._active -= 1
            self._per_name[target.name] -= 1

    def spawn(self, target: Target, payload: bytes, timeout_s: int) -> None:
        """An asynchronous call: it runs in the background and its answer is only logged."""
        task = asyncio.create_task(self._background(target, payload, timeout_s))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _background(self, target: Target, payload: bytes, timeout_s: int) -> None:
        try:
            await self.invoke(target, payload, timeout_s)
        except Refused as refused:
            log.info("asynchronous call refused: %s", refused.code)
        except Exception as error:
            log.error("asynchronous call failed: %s", type(error).__name__)

    async def forget(self, name: str) -> None:
        """Removes the boxes of every copy of a function, for a delete or a change of its code or
        settings."""
        for key in [k for k, boxes in self._boxes.items() if any(b.name == name for b in boxes)]:
            await self._drop_key(key)

    async def remove_images(self, name: str) -> None:
        """Removes the images built for a deleted function. They are ours, found by their label."""
        prefix = code_files.image_prefix(name)
        if self.driver.settings.cloud_run_containers:
            for tag in await self.driver.images_of(prefix):
                await self.driver.image_remove(tag)
        self._built = {tag for tag in self._built if not tag.startswith(prefix)}

    async def _call(self, target: Target, payload: bytes, timeout_s: int) -> Outcome:
        box = self._idle_box(target)
        if box is None:
            box = await self._start(target)
        try:
            return await self._post(box, payload, timeout_s)
        except httpx.TimeoutException:
            # A call past its timeout ends the box, as Lambda ends the sandbox of that call.
            await self._drop(box)
            return Outcome(_timed_out(timeout_s), "Unhandled")
        except httpx.HTTPError:
            await self._drop(box)
            raise ContainerError(
                "The function box did not answer, so the call was not finished."
            ) from None
        except ContainerError:
            # The box never answered in time: it is removed, so it does not keep its share of the
            # limits.
            await self._drop(box)
            raise
        finally:
            if box in self._boxes.get(box.key, []):
                box.busy = False
                box.used = self._clock()

    def _idle_box(self, target: Target) -> Box | None:
        boxes = self._boxes.get(target.box_key, [])
        for box in boxes:
            if not box.busy:
                box.busy = True
                return box
        return None

    async def _start(self, target: Target) -> Box:
        await self.sweep()
        image = await self._image(target)
        key = target.box_key
        name = f"{BOX_PREFIX}{key[:12]}-{uuid.uuid4().hex[:8]}"
        env = _env(target)
        for _ in range(PORT_TRIES):
            port = self._rng.randint(
                self.driver.settings.container_port_min, self.driver.settings.container_port_max
            )
            spec = self._spec(name, image, target, env, port)
            try:
                started = await self.driver.run(spec)
            except ContainerError as error:
                if "in use" in error.message and "port" in error.message:
                    continue
                raise
            box = Box(
                ref=started.id, name=target.name, port=port, key=key, busy=True, used=self._clock()
            )
            self._boxes.setdefault(key, []).append(box)
            return box
        raise ContainerError("No free port was found on 127.0.0.1 for the function: try again.")

    def _spec(
        self, name: str, image: str, target: Target, env: dict[str, str], port: int
    ) -> ContainerSpec:
        memory = int(target.config.get("memory_mb", 128))
        cpus = max(0.05, min(memory / MB_PER_CPU, float(self.driver.settings.container_max_cpus)))
        disk = int(target.config.get("ephemeral_mb", 512))
        return ContainerSpec(
            name=name,
            image=image,
            memory_mb=memory,
            cpus=round(cpus, 2),
            pids=128,
            disk_mb=max(64, min(disk, self.driver.settings.container_max_disk_mb)),
            env=env,
            ports={RUNTIME_PORT: port},
            command=(str(target.config["handler"]),) if target.config.get("handler") else (),
        )

    async def _image(self, target: Target) -> str:
        """The image a box runs: the function's own image, or one built from its code on the base
        image."""
        if target.image_uri is not None:
            tag = target.image_uri
            if self.settings.functions_pull_images and tag not in self._built:
                await self.driver.image_pull(tag)
                self._built.add(tag)
            return tag
        if self.files_dir is None:
            raise invalid(
                "Building function images needs CONTAINER_FILES_DIR set to a folder first."
            )
        if target.code is None:
            raise invalid("The function has no code to run.")
        tag = code_files.image_tag(target.name, target.sha256)
        if tag in self._built:
            return tag
        base = image_base(target.config, self.settings)
        if self.settings.functions_pull_images:
            await self.driver.image_pull(base)
        code = code_files.Code(data=target.code, sha256=target.sha256, size=len(target.code))
        context = code_files.build_context(
            self.files_dir,
            target.files_key,
            code,
            base,
            self.settings.functions_max_unzipped_mb,
            target.layers,
        )
        await self.driver.image_build(context, tag)
        self._built.add(tag)
        return tag

    async def _post(self, box: Box, payload: bytes, timeout_s: int) -> Outcome:
        url = f"http://127.0.0.1:{box.port}{INVOKE_PATH}"
        deadline = self._clock() + self.settings.functions_init_seconds
        while True:
            try:
                resp = await self._http.post(url, content=payload, timeout=float(timeout_s) + 5.0)
                box.served = True
                break
            except (httpx.ConnectError, httpx.ReadError) as error:
                # The box has not opened its port yet, or Docker's port is open and the runtime
                # behind it is not, which resets the connection: the call waits and tries again.
                # Only a new box is waited for. One that has answered before may have run the
                # call, so it is not sent again.
                if isinstance(error, httpx.ReadError) and box.served:
                    raise
                if self._clock() >= deadline:
                    raise ContainerError(
                        "The function did not start in time, so the call was not run."
                    ) from None
                await self._sleep(POLL_SECONDS)
        failed = (
            resp.status_code >= 400
            or "x-amz-function-error" in resp.headers
            or "lambda-runtime-function-error-type" in resp.headers
        )
        return Outcome(resp.content, "Unhandled" if failed else None, resp.status_code)

    async def sweep(self) -> None:
        """Removes the idle boxes that have waited longer than the limit. Called when a box is
        wanted."""
        cutoff = self._clock() - self.settings.functions_idle_seconds
        for key in list(self._boxes):
            for box in [b for b in self._boxes[key] if not b.busy and b.used < cutoff]:
                await self._drop(box)

    async def _drop(self, box: Box) -> None:
        boxes = self._boxes.get(box.key, [])
        if box in boxes:
            boxes.remove(box)
        if not boxes:
            self._boxes.pop(box.key, None)
        await self._remove(box.ref)

    async def _drop_key(self, key: str) -> None:
        for box in list(self._boxes.get(key, [])):
            await self._drop(box)

    async def _remove(self, ref: str) -> None:
        """Stops and removes one box. A box already gone is fine: the goal is that it is not
        there."""
        try:
            await self.driver.stop(ref, 2)
        except ContainerError:
            pass
        try:
            await self.driver.remove(ref)
        except ContainerError:
            pass


def _env(target: Target) -> dict[str, str]:
    """The function's own variables, and the ones the Lambda runtime expects, which win over the
    function's.

    No cloud key is passed in: a function has no rights on this machine beyond its own code.
    """
    env = dict(target.config.get("env", {}))
    env.update(
        {
            "AWS_LAMBDA_FUNCTION_NAME": target.name,
            "AWS_LAMBDA_FUNCTION_MEMORY_SIZE": str(target.config.get("memory_mb", 128)),
            "AWS_LAMBDA_FUNCTION_VERSION": target.version,
            "AWS_REGION": target.region,
            "AWS_DEFAULT_REGION": target.region,
        }
    )
    if target.config.get("handler"):
        env["_HANDLER"] = str(target.config["handler"])
    return env


def _timed_out(timeout_s: int) -> bytes:
    """The payload of a call that ran past its timeout. The wording is ours: the model does not fix
    it."""
    return json.dumps({"errorMessage": f"Task timed out after {timeout_s:.2f} seconds"}).encode(
        "utf-8"
    )


_runtime: Runtime | None = None


def set_runtime(runtime: Runtime | None) -> None:
    """Set once by the server at start, with the container driver. None turns functions off."""
    global _runtime
    _runtime = runtime


def maybe_runtime() -> Runtime | None:
    """The runtime if it is started, or None: a delete needs no containers, so it only looks."""
    return _runtime


def get_runtime() -> Runtime:
    """The runtime, or the refusal that says what is missing: functions need the container
    service."""
    if _runtime is None:
        raise refuse_feature(
            "Running functions, because the container service is not started on this server"
        )
    return _runtime

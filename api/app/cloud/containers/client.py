"""The one HTTP client for the Docker socket, and the one place where Docker's errors become plain
sentences."""

from __future__ import annotations

from typing import Any

import httpx

from app.cloud.containers.errors import ContainerError, ContainerRefused, ContainerTimeout
from app.cloud.containers.settings_containers import ContainerSettings

OFF = "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
NO_SERVICE = "The container service did not answer: check that Docker is running on this machine."
TIMED_OUT = "The container service took too long; the work may still be running."

# Docker's own words, in lower case, and the plain sentence we show for each.
KNOWN_FAILURES = (
    ("port is already allocated", "That port is already in use on this machine."),
    ("address already in use", "That port is already in use on this machine."),
    ("already in use by container", "A container with that name already exists."),
    (
        "storage-opt",
        "The disk limit needs an xfs disk with project quotas, which this machine does not have.",
    ),
    ("no such image", "That image is not on this machine yet: pull it first."),
)


def require_on(settings: ContainerSettings) -> None:
    """Checked first in every call, so that nothing touches the socket while containers are off."""
    if not settings.cloud_run_containers:
        raise ContainerRefused(OFF)


def failure(resp: httpx.Response, action: str, missing: str | None = None) -> ContainerError:
    """Turn a refused answer into one sentence. A 404 uses the caller's `missing` sentence when it
    has one."""
    if resp.status_code == 404 and missing:
        return ContainerError(missing)
    msg = _message(resp)
    low = msg.lower()
    for needle, plain in KNOWN_FAILURES:
        if needle in low:
            return ContainerError(plain)
    if msg:
        return ContainerError(f"Could not {action}: {msg}")
    return ContainerError(f"Could not {action}: the container service answered {resp.status_code}.")


def _message(resp: httpx.Response) -> str:
    """Docker's `message` field, cut to 200 printable characters."""
    try:
        data: Any = resp.json()
    except ValueError:
        return ""
    if not isinstance(data, dict) or not isinstance(data.get("message"), str):
        return ""
    return "".join(c for c in data["message"][:200] if c.isprintable())


class DockerClient:
    """Speaks HTTP to the socket. Tests pass a fake transport, so no real socket is needed."""

    def __init__(self, socket_path: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if transport is None:
            transport = httpx.AsyncHTTPTransport(uds=socket_path)
        self._http = httpx.AsyncClient(base_url="http://docker", transport=transport, timeout=30.0)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def send(
        self,
        action: str,
        method: str,
        path: str,
        *,
        expect: tuple[int, ...] = (200,),
        missing: str | None = None,
        wait_s: float = 30.0,
        **kwargs: Any,
    ) -> httpx.Response:
        """One call. A timeout and a dead socket are different sentences, so the owner knows what to
        check."""
        try:
            resp = await self._http.request(method, path, timeout=wait_s, **kwargs)
        except httpx.TimeoutException:
            raise ContainerTimeout(TIMED_OUT) from None
        except httpx.HTTPError:
            raise ContainerError(NO_SERVICE) from None
        if resp.status_code not in expect:
            raise failure(resp, action, missing)
        return resp

    async def get_capped(
        self,
        action: str,
        path: str,
        *,
        cap: int,
        too_big: str,
        missing: str | None = None,
        wait_s: float = 120.0,
        **kwargs: Any,
    ) -> bytes:
        """Reads an answer of at most `cap` bytes while it arrives, so a large copy stops early."""
        try:
            async with self._http.stream("GET", path, timeout=wait_s, **kwargs) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise failure(resp, action, missing)
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf += chunk
                    if len(buf) > cap:
                        raise ContainerError(too_big)
                return bytes(buf)
        except httpx.TimeoutException:
            raise ContainerTimeout(TIMED_OUT) from None
        except httpx.HTTPError:
            raise ContainerError(NO_SERVICE) from None

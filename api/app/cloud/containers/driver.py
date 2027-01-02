"""The shared container driver: runs, stops and looks at containers through the Docker socket.

Every call checks first that containers are on. It then checks the spec and the totals, and touches
only what carries our label.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from app.cloud.containers.body import container_body, container_labels
from app.cloud.containers.client import DockerClient, require_on
from app.cloud.containers.copy_ops import CopyOps
from app.cloud.containers.errors import ContainerError, ContainerRefused, ContainerTimeout
from app.cloud.containers.images import ImageOps
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import (
    LABEL,
    LABEL_CPUS,
    LABEL_DISK,
    LABEL_MEMORY,
    LABEL_NETWORK,
    ContainerSpec,
    check_command,
    check_exec_env,
    check_name,
    check_range,
    check_ref,
    check_spec,
)
from app.cloud.containers.stream import demux

MAX_LOG_BYTES = 256 * 1024
MAX_EXEC_BYTES = 64 * 1024
# The longest wait for a container to end, and so the longest one-off job.
MAX_JOB_SECONDS = 3600
# A job that runs past its time limit gets this long to stop before it is killed.
JOB_STOP_SECONDS = 10
NOT_FOUND = "No such container on this machine."
NO_VOLUME = "No such volume on this machine: create it first."
NO_IMAGE = "That image is not on this machine yet: pull it first."
NOT_OURS = "That container was not made by this app, so it is left alone."
NOT_OURS_VOLUME = "That volume was not made by this app, so it is left alone."
NOT_OURS_NETWORK = "That network was not made by this app, so it is left alone."
NO_NETWORK = "That network is not on this machine yet: make it first."
NOT_UP = "The container {name} must be running before this one starts, so this one was not started."
NOT_HEALTHY = "The container {name} is not healthy yet, so this one was not started."
NOT_DONE = "The container did not finish within {s} seconds, so it is still running."
NO_EXIT_CODE = "The container service did not say how the container ended."


@dataclass(frozen=True)
class Started:
    id: str
    name: str
    network: str
    # Container port -> host port, all on 127.0.0.1.
    ports: dict[int, int]


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    output: str


@dataclass(frozen=True)
class JobResult:
    # None when the job ran past its time limit and was stopped, so it has no exit code.
    exit_code: int | None
    output: str
    timed_out: bool


class ContainerDriver(ImageOps, CopyOps):
    def __init__(self, settings: ContainerSettings, client: DockerClient | None = None) -> None:
        self.settings = settings
        self.client = client or DockerClient(settings.container_socket)
        # Totals are checked and used under one lock, so two runs cannot both fit into the last of
        # them.
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self.client.aclose()

    async def run(self, spec: ContainerSpec) -> Started:
        require_on(self.settings)
        check_spec(spec, self.settings)
        await self._check_after(spec.after)
        return await self._make(spec, start=True)

    async def _make(self, spec: ContainerSpec, *, start: bool) -> Started:
        """Makes the container and its network, and starts it if asked. Starting happens under the
        lock, so the totals count it.

        A shared network is made by network_create and is never removed here, so only a container's
        own network is undone.
        """
        name = self.settings.container_name_prefix + spec.name
        shared = self.settings.container_name_prefix + spec.network if spec.network else ""
        own = "" if shared else f"{name}-net"
        net = shared or own
        async with self._lock:
            await self._check_totals(
                memory_mb=spec.memory_mb, cpus=spec.cpus, disk_mb=spec.disk_mb, new=1
            )
            volumes = await self._mount_map(spec.mounts)
            if shared:
                if not await self._network_or_none(shared):
                    raise ContainerError(NO_NETWORK)
            else:
                await self._make_network(own)
            try:
                cid = await self._make_container(name, spec, net, volumes, owned=not shared)
            except ContainerError:
                await self._undo(None, own)
                raise
            if start:
                try:
                    await self.client.send(
                        "start the container",
                        "POST",
                        f"/containers/{cid}/start",
                        expect=(204, 304),
                        missing=NOT_FOUND,
                    )
                except ContainerError:
                    await self._undo(cid, own)
                    raise
        return Started(id=cid, name=name, network=net, ports=dict(spec.ports))

    async def _check_after(self, names: tuple[str, ...]) -> None:
        """Each container this one waits for must be running, and healthy when it has a check.
        Nothing is started otherwise."""
        for short in names:
            full = self.settings.container_name_prefix + short
            resp = await self.client.send(
                "look at the container", "GET", f"/containers/{full}/json", expect=(200, 404)
            )
            if resp.status_code == 404:
                raise ContainerError(NOT_UP.format(name=short))
            data = resp.json()
            if ((data.get("Config") or {}).get("Labels") or {}).get(LABEL) != "1":
                raise ContainerRefused(NOT_OURS)
            if not (data.get("State") or {}).get("Running"):
                raise ContainerError(NOT_UP.format(name=short))
            if _health(data) in ("starting", "unhealthy"):
                raise ContainerError(NOT_HEALTHY.format(name=short))

    async def network_create(self, name: str) -> None:
        """One network for an app's containers, so they reach each other by name. It is kept when it
        is already there."""
        require_on(self.settings)
        check_name(name)
        full = self.settings.container_name_prefix + name
        async with self._lock:
            if not await self._network_or_none(full):
                await self._make_network(full)

    async def network_remove(self, name: str) -> None:
        """Removes our network. One that is not there does nothing. Docker refuses while a container
        is still on it."""
        require_on(self.settings)
        check_name(name)
        await self._drop_network(self.settings.container_name_prefix + name)

    async def wait(self, ref: str, timeout_s: int = 60) -> int:
        """Waits until the container stops and returns its exit code. Past the time limit it is
        still running, and that is said."""
        require_on(self.settings)
        check_range(timeout_s, 1, MAX_JOB_SECONDS, "time in seconds")
        data = await self._own(ref)
        try:
            resp = await self.client.send(
                "wait for the container",
                "POST",
                f"/containers/{data['Id']}/wait",
                params={"condition": "not-running"},
                wait_s=float(timeout_s),
                missing=NOT_FOUND,
            )
        except ContainerTimeout:
            raise ContainerTimeout(NOT_DONE.format(s=timeout_s)) from None
        code = resp.json().get("StatusCode")
        if not isinstance(code, int):
            raise ContainerError(NO_EXIT_CODE)
        return code

    async def run_job(self, spec: ContainerSpec, timeout_s: int = 300) -> JobResult:
        """A one-off job: starts it, waits for its exit or stops it at the time limit, keeps its
        last log lines, then removes it."""
        require_on(self.settings)
        check_range(timeout_s, 1, MAX_JOB_SECONDS, "time in seconds")
        started = await self.run(spec)
        try:
            code, timed_out = await self._finish(started.id, timeout_s)
            output = await self.logs(started.id)
        finally:
            await self.remove(started.id)
        return JobResult(exit_code=code, output=output, timed_out=timed_out)

    async def _finish(self, cid: str, timeout_s: int) -> tuple[int | None, bool]:
        try:
            return await self.wait(cid, timeout_s), False
        except ContainerTimeout:
            await self.stop(cid, grace_s=JOB_STOP_SECONDS)
            return None, True

    async def inspect(self, ref: str) -> dict[str, Any]:
        require_on(self.settings)
        data = await self._own(ref)
        state = data.get("State") or {}
        config = data.get("Config") or {}
        return {
            "id": data.get("Id", ""),
            "name": str(data.get("Name", "")).lstrip("/"),
            "status": state.get("Status", ""),
            "running": bool(state.get("Running")),
            "health": _health(data),
            "image": config.get("Image", ""),
            "labels": config.get("Labels") or {},
        }

    async def list_ours(self) -> list[dict[str, Any]]:
        require_on(self.settings)
        return [_summary(c) for c in await self._ours_containers()]

    async def start(self, ref: str) -> None:
        require_on(self.settings)
        data = await self._own(ref)
        await self.client.send(
            "start the container",
            "POST",
            f"/containers/{data['Id']}/start",
            expect=(204, 304),
            missing=NOT_FOUND,
        )

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        require_on(self.settings)
        check_range(grace_s, 0, 120, "stop wait in seconds")
        data = await self._own(ref)
        await self.client.send(
            "stop the container",
            "POST",
            f"/containers/{data['Id']}/stop",
            params={"t": str(grace_s)},
            expect=(204, 304),
            missing=NOT_FOUND,
            wait_s=grace_s + 30.0,
        )

    async def remove(self, ref: str) -> None:
        require_on(self.settings)
        data = await self._own(ref)
        await self.client.send(
            "remove the container",
            "DELETE",
            f"/containers/{data['Id']}",
            params={"force": "1", "v": "1"},
            expect=(204,),
            missing=NOT_FOUND,
        )
        net = ((data.get("Config") or {}).get("Labels") or {}).get(LABEL_NETWORK)
        if net:
            await self._drop_network(net)

    async def logs(self, ref: str, tail: int = 200) -> str:
        require_on(self.settings)
        check_range(tail, 1, 1000, "number of log lines")
        data = await self._own(ref)
        resp = await self.client.send(
            "read the logs",
            "GET",
            f"/containers/{data['Id']}/logs",
            params={"stdout": "1", "stderr": "1", "tail": str(tail)},
            missing=NOT_FOUND,
        )
        return demux(resp.content, MAX_LOG_BYTES).decode("utf-8", "replace")

    async def execute(
        self,
        ref: str,
        command: list[str],
        timeout_s: int = 60,
        *,
        env: Mapping[str, str] | None = None,
    ) -> ExecResult:
        require_on(self.settings)
        words = check_command(command)
        variables = check_exec_env(env)
        check_range(timeout_s, 1, 600, "time in seconds")
        data = await self._own(ref)
        if not (data.get("State") or {}).get("Running"):
            raise ContainerError("The container is not running, so the command cannot run in it.")
        cid = data["Id"]
        made = await self.client.send(
            "start the command",
            "POST",
            f"/containers/{cid}/exec",
            json={
                "AttachStdout": True,
                "AttachStderr": True,
                "Tty": False,
                "Cmd": list(words),
                "Env": [f"{key}={value}" for key, value in variables.items()],
            },
            expect=(201,),
            missing=NOT_FOUND,
        )
        eid = str(made.json()["Id"])
        ran = await self.client.send(
            "run the command",
            "POST",
            f"/exec/{eid}/start",
            json={"Detach": False, "Tty": False},
            wait_s=float(timeout_s),
            expect=(200,),
        )
        info = (
            await self.client.send("read the command's result", "GET", f"/exec/{eid}/json")
        ).json()
        code = info.get("ExitCode")
        if code is None:
            raise ContainerError("The command has not finished, so there is no result yet.")
        output = demux(ran.content, MAX_EXEC_BYTES).decode("utf-8", "replace")
        return ExecResult(exit_code=int(code), output=output)

    async def volume_create(self, name: str, size_mb: int) -> None:
        """A volume's size is counted in the totals. Docker's local volumes do not enforce it."""
        require_on(self.settings)
        check_name(name)
        check_range(size_mb, 64, self.settings.container_total_disk_mb, "disk in MB")
        full = self.settings.container_name_prefix + name
        labels = {LABEL: "1", LABEL_DISK: str(size_mb)}
        async with self._lock:
            # A volume that is already ours is kept as it is, and its size was counted when it was
            # made.
            if await self._volume_or_none(full):
                return
            await self._check_totals(memory_mb=0, cpus=0.0, disk_mb=size_mb, new=0)
            await self.client.send(
                "create the volume",
                "POST",
                "/volumes/create",
                json={"Name": full, "Driver": "local", "Labels": labels},
                expect=(201,),
            )

    async def volume_remove(self, name: str) -> None:
        require_on(self.settings)
        check_name(name)
        full = self.settings.container_name_prefix + name
        await self._own_volume(full)
        await self.client.send(
            "remove the volume", "DELETE", f"/volumes/{full}", expect=(204,), missing=NO_VOLUME
        )

    async def _own(self, ref: str) -> dict[str, Any]:
        """The container's inspect data, only if it carries our label. Anything else is left
        alone."""
        check_ref(ref)
        resp = await self.client.send(
            "look at the container", "GET", f"/containers/{ref}/json", missing=NOT_FOUND
        )
        data: dict[str, Any] = resp.json()
        labels = (data.get("Config") or {}).get("Labels") or {}
        if labels.get(LABEL) != "1":
            raise ContainerRefused(NOT_OURS)
        return data

    async def _volume_or_none(self, full: str) -> bool:
        """True when our volume is there, False when it is missing. One that is not ours is refused
        and left alone."""
        resp = await self.client.send(
            "look at the volume", "GET", f"/volumes/{full}", expect=(200, 404)
        )
        if resp.status_code == 404:
            return False
        if (resp.json().get("Labels") or {}).get(LABEL) != "1":
            raise ContainerRefused(NOT_OURS_VOLUME)
        return True

    async def _own_volume(self, full: str) -> dict[str, Any]:
        check_ref(full)
        resp = await self.client.send(
            "look at the volume", "GET", f"/volumes/{full}", missing=NO_VOLUME
        )
        data: dict[str, Any] = resp.json()
        if (data.get("Labels") or {}).get(LABEL) != "1":
            raise ContainerRefused(NOT_OURS_VOLUME)
        return data

    async def _mount_map(self, mounts: dict[str, str]) -> dict[str, str]:
        """Our short volume names become full names, each checked to be ours and to exist."""
        out: dict[str, str] = {}
        for short, path in mounts.items():
            full = self.settings.container_name_prefix + short
            await self._own_volume(full)
            out[full] = path
        return out

    async def _make_network(self, net: str) -> None:
        body = {"Name": net, "Driver": "bridge", "CheckDuplicate": True, "Labels": {LABEL: "1"}}
        await self.client.send(
            "make the network", "POST", "/networks/create", json=body, expect=(201,)
        )

    async def _make_container(
        self, name: str, spec: ContainerSpec, net: str, volumes: dict[str, str], *, owned: bool
    ) -> str:
        body = container_body(spec, net, volumes, container_labels(spec, net, owned))
        resp = await self.client.send(
            "create the container",
            "POST",
            "/containers/create",
            params={"name": name},
            json=body,
            expect=(201,),
            missing=NO_IMAGE,
        )
        return str(resp.json()["Id"])

    async def _network_or_none(self, net: str) -> bool:
        """True when our network is there, False when it is missing. One that is not ours is refused
        and left alone."""
        resp = await self.client.send(
            "look at the network", "GET", f"/networks/{net}", expect=(200, 404)
        )
        if resp.status_code == 404:
            return False
        if (resp.json().get("Labels") or {}).get(LABEL) != "1":
            raise ContainerRefused(NOT_OURS_NETWORK)
        return True

    async def _drop_network(self, net: str) -> None:
        """Removes our network. A network that is missing or not ours is left as it is."""
        if await self._network_or_none(net):
            await self.client.send(
                "remove the network", "DELETE", f"/networks/{net}", expect=(204,)
            )

    async def _undo(self, cid: str | None, net: str) -> None:
        """Removes what one failed run made. Its own errors are hidden, so the first error is the
        one shown. No network is removed when `net` is empty."""
        if cid:
            with suppress(ContainerError):
                await self.client.send(
                    "remove the container",
                    "DELETE",
                    f"/containers/{cid}",
                    params={"force": "1", "v": "1"},
                    expect=(204,),
                )
        if net:
            with suppress(ContainerError):
                await self._drop_network(net)

    async def _ours_containers(self) -> list[dict[str, Any]]:
        params = {"all": "1", "filters": json.dumps({"label": [f"{LABEL}=1"]})}
        resp = await self.client.send(
            "list the containers", "GET", "/containers/json", params=params
        )
        return list(resp.json() or [])

    async def _ours_volumes(self) -> list[dict[str, Any]]:
        params = {"filters": json.dumps({"label": [f"{LABEL}=1"]})}
        resp = await self.client.send("list the volumes", "GET", "/volumes", params=params)
        vols = (resp.json() or {}).get("Volumes") or []
        return [{"labels": v.get("Labels") or {}} for v in vols]

    async def _check_totals(self, *, memory_mb: int, cpus: float, disk_mb: int, new: int) -> None:
        """The totals of all our containers and volumes, with what this call adds. Labels hold each
        limit."""
        s = self.settings
        boxes = [_summary(c) for c in await self._ours_containers()]
        vols = await self._ours_volumes()
        if len(boxes) + new > s.container_total_containers:
            raise ContainerRefused(
                "This machine already has the most containers its limit allows "
                f"({s.container_total_containers})."
            )
        running = [b for b in boxes if b["state"] == "running"]
        if sum(_num(b, LABEL_MEMORY) for b in running) + memory_mb > s.container_total_memory_mb:
            raise ContainerRefused("Running this would pass the memory limit of this machine.")
        if sum(_num(b, LABEL_CPUS) for b in running) + cpus > s.container_total_cpus:
            raise ContainerRefused("Running this would pass the CPU limit of this machine.")
        disk = sum(_num(b, LABEL_DISK) for b in boxes) + sum(_num(v, LABEL_DISK) for v in vols)
        if disk + disk_mb > s.container_total_disk_mb:
            raise ContainerRefused(
                "This would pass the disk limit of this machine for our containers and volumes."
            )


def _health(data: dict[str, Any]) -> str:
    """Docker's health status: starting, healthy or unhealthy. A container without a check says
    none."""
    health = (data.get("State") or {}).get("Health") or {}
    return str(health.get("Status") or "none")


def _summary(c: dict[str, Any]) -> dict[str, Any]:
    names = c.get("Names") or []
    return {
        "id": c.get("Id", ""),
        "name": str(names[0]).lstrip("/") if names else "",
        "state": c.get("State", ""),
        "labels": c.get("Labels") or {},
    }


def _num(item: dict[str, Any], key: str) -> float:
    """A limit from a label. Ours always parse; a label that does not is counted as zero, not as a
    crash."""
    try:
        return float(item["labels"].get(key, 0))
    except (TypeError, ValueError):
        return 0.0

"""Helpers for the Amazon container tests: a fake container driver in memory, and the calls in each
shape.

The fake keeps containers in a dict. It refuses what the real driver refuses, with the same
sentences where a test checks them, so the calls above it are tested without Docker.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx

from app.cloud.auth import add_key
from app.cloud.containers import (
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
    Started,
)

from .conftest import SECRET, Aws

OFF = "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."


def settings(**kw: Any) -> ContainerSettings:
    """Settings that ignore any .env file. Containers are on unless a test says otherwise."""
    base: dict[str, Any] = {"cloud_run_containers": True}
    base.update(kw)
    return ContainerSettings.model_validate(base)


@dataclass
class FakeContainer:
    spec: ContainerSpec
    running: bool = True


@dataclass
class FakeDriver:
    """The driver's calls over a dict. `settings` is read by the calls the way the real driver's
    is."""

    settings: ContainerSettings = field(default_factory=settings)
    boxes: dict[str, FakeContainer] = field(default_factory=dict)
    next_id: int = 0
    fail_run: str | None = None

    async def run(self, spec: ContainerSpec) -> Started:
        if not self.settings.cloud_run_containers:
            raise ContainerRefused(OFF)
        if self.fail_run:
            raise ContainerError(self.fail_run)
        if spec.user.split(":")[0] in ("0", "root"):
            raise ContainerRefused("A container may not run as root.")
        if spec.memory_mb > self.settings.container_max_memory_mb:
            raise ContainerError(
                f"The memory in MB must be from 16 to {self.settings.container_max_memory_mb}."
            )
        self.next_id += 1
        cid = f"{self.next_id:064x}"
        self.boxes[cid] = FakeContainer(spec)
        return Started(id=cid, name=spec.name, network=f"{spec.name}-net", ports=dict(spec.ports))

    def _box(self, ref: str) -> FakeContainer:
        box = self.boxes.get(ref)
        if box is None:
            raise ContainerError("No such container on this machine.")
        return box

    async def inspect(self, ref: str) -> dict[str, Any]:
        if not self.settings.cloud_run_containers:
            raise ContainerRefused(OFF)
        box = self._box(ref)
        return {
            "id": ref,
            "running": box.running,
            "status": "running" if box.running else "exited",
            "image": box.spec.image,
            "labels": {},
        }

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self._box(ref).running = False

    async def start(self, ref: str) -> None:
        self._box(ref).running = True

    async def remove(self, ref: str) -> None:
        self._box(ref)
        del self.boxes[ref]

    async def wait(self, ref: str, timeout_s: int = 60) -> int:
        """A stopped box returns at once, as the real driver's wait does; its exit code is 0."""
        if self._box(ref).running:
            raise ContainerError("The container is still running.")
        return 0

    async def logs(self, ref: str, tail: int = 200) -> str:
        """The box's output: its command's line, once it has run."""
        return f"ran {self._box(ref).spec.image}\n"

    async def aclose(self) -> None:
        return None

    def exit_all(self) -> None:
        """Makes every container exit on its own, as a command that ends does."""
        for box in self.boxes.values():
            box.running = False


async def add_boxes_key(cloud: Any) -> None:
    """A key with the containers option, whose names start with app-."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "test-boxes", "test-boxes-secret", container_prefix="app-"
        )


async def add_other_key(cloud: Any) -> None:
    """A second key with the containers option, whose names start with other-."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session,
            SECRET,
            None,
            None,
            "test-other",
            "test-other-secret",
            container_prefix="other-",
        )


async def add_plain_key(cloud: Any) -> None:
    """A key without the containers option: it may use no names and run no machines."""
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "test-plain", "test-plain-secret")


class Ecs:
    """Calls Amazon's ECS JSON protocol through the server, signed as an AWS SDK signs them."""

    def __init__(self, aws: Aws) -> None:
        self.aws = aws

    async def call(self, op: str, **params: Any) -> tuple[int, dict[str, Any]]:
        body = json.dumps(params).encode()
        headers = {
            "content-type": "application/x-amz-json-1.1",
            "x-amz-target": f"AmazonEC2ContainerServiceV20141113.{op}",
        }
        response = await self.aws.send("POST", "/", body, headers, "ecs")
        return response.status_code, response.json()

    async def ok(self, op: str, **params: Any) -> dict[str, Any]:
        status, data = await self.call(op, **params)
        if status != 200:
            raise AssertionError(f"{op} failed: {data}")
        return data

    async def refused(self, op: str, **params: Any) -> tuple[str, str]:
        status, data = await self.call(op, **params)
        assert status >= 400, data
        return data["__type"], data["message"]


class Ec2:
    """Calls Amazon's EC2 query form through the server, signed for the ec2 service."""

    def __init__(self, aws: Aws) -> None:
        self.aws = aws

    async def call(self, action: str, **form: Any) -> tuple[int, ElementTree.Element]:
        pairs = {"Action": action, "Version": "2016-11-15"} | {k: str(v) for k, v in form.items()}
        headers = {"content-type": "application/x-www-form-urlencoded"}
        response = await self.aws.send("POST", "/", urlencode(pairs).encode(), headers, "ec2")
        root = ElementTree.fromstring(response.content)
        for node in root.iter():
            node.tag = node.tag.split("}")[-1]
        return response.status_code, root

    async def ok(self, action: str, **form: Any) -> ElementTree.Element:
        status, root = await self.call(action, **form)
        if status != 200:
            raise AssertionError(f"{action} failed: {ElementTree.tostring(root)!r}")
        return root

    async def refused(self, action: str, **form: Any) -> tuple[str, str]:
        status, root = await self.call(action, **form)
        assert status >= 400
        error = root.find("Errors/Error")
        assert error is not None
        return error.findtext("Code", ""), error.findtext("Message", "")


def http_for(cloud: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")

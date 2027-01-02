"""Helpers for the Azure container and machine tests that call the server through its door: the
switches turned on by environment, a key of the owner and a key with a prefix, the bearer token of
each, and a fake box that keeps containers and volumes in memory. No Azure account is called."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import azure_containers_run as run
from app.cloud.compute.settings_azure_containers import azure_containers_settings
from app.cloud.containers import ContainerDriver
from app.cloud.keys import make_azure
from app.config import Settings
from tests.cloud.network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    bearer,
    call,
    error_code,
    http,
)
from tests.cloud.test_compute_azure_vms_disks import FakeBox

SUB = "0f6c1b2a-3d4e-4f50-8a6b-7c8d9e0f1a2b"
RG = f"/subscriptions/{SUB}/resourceGroups/rg"
CI = f"{RG}/providers/Microsoft.ContainerInstance"
GROUPS = f"{CI}/containerGroups"
APPS = f"{RG}/providers/Microsoft.App"
ENVS = f"{APPS}/managedEnvironments"
VMS = f"{RG}/providers/Microsoft.Compute/virtualMachines"
IMAGES = '{"Canonical/0001/22_04": "local/ubuntu:22.04"}'


@dataclass
class Box(FakeBox):
    """The fake box, with the logs call that a container group's logs ask for. Each log request is
    kept, so a test can see the tail it asked for."""

    logged: list[tuple[str, int]] = field(default_factory=list)

    async def logs(self, ref: str, tail: int = 200) -> str:
        self.logged.append((ref, tail))
        return f"log of {ref}"


@pytest.fixture
def switches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Turns the container and machine switches on, and reads the settings again, then again when
    the test ends."""
    monkeypatch.setenv("CLOUD_AZURE_CONTAINERS", "true")
    monkeypatch.setenv("CLOUD_AZURE_VMS", "true")
    monkeypatch.setenv("CLOUD_AZURE_VMS_IMAGES", IMAGES)
    azure_containers_settings.cache_clear()
    yield
    azure_containers_settings.cache_clear()


@pytest.fixture
def box(switches: None) -> Iterator[Box]:
    """A fake driver in place of Docker, for the whole test."""
    fake = Box()
    run.use_driver(cast(ContainerDriver, fake))
    yield fake
    run.use_driver(None)


async def make_key(cloud: FastAPI, settings: Settings, **prefixes: str | None) -> dict[str, str]:
    """A new Azure key with the given prefixes, as the owner's key would be."""
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, settings, None, **prefixes)
    return dict(line.split("=", 1) for line in text.splitlines())


@pytest.fixture
async def owner(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    """A key that may use every container and machine name."""
    return await make_key(cloud, cloud_settings, containers="", vms="")


@pytest.fixture
async def owner_headers(http: httpx.AsyncClient, owner: dict[str, str]) -> dict[str, str]:
    """The owner's token for the resource manager."""
    return await bearer(http, owner)


@pytest.fixture
async def limited(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    """A key that may use only the names that start with app-."""
    return await make_key(cloud, cloud_settings, containers="app-", vms="app-")


@pytest.fixture
async def limited_headers(http: httpx.AsyncClient, limited: dict[str, str]) -> dict[str, str]:
    return await bearer(http, limited)

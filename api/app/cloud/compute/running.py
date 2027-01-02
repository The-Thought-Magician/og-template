"""Starts the compute part's background work when the server starts, and stops it when the server
stops.

The runners and the container runtime are made only when CLOUD_RUN_CONTAINERS is true. With it off,
nothing is handed to a runner, so each call that needs a box is refused by its own part with the
plain sentence that says why. The Lambda worker and the event source poller also need functions on.
Each loop is off unless its switch is on, and none of them touches the Docker socket by itself.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.compute import (
    amazon_async_worker,
    amazon_containers_jobs,
    amazon_event_poller,
    amazon_functions_execute,
    azure_pipelines_run,
    azure_registry_calls,
    azure_registry_runs,
    google_functions_handoff,
    google_gen1_handoff,
)
from app.cloud.compute.amazon_containers_common import close_driver, current_driver
from app.cloud.compute.amazon_containers_jobs import TaskWatcher
from app.cloud.compute.amazon_functions_execute import Executor
from app.cloud.compute.amazon_functions_run import Runtime, set_runtime
from app.cloud.compute.azure_pipelines_run import AzureRunner
from app.cloud.compute.azure_registry_runs import RunRunner
from app.cloud.compute.google_functions_runner import GoogleRunner
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.containers.settings_containers import ContainerSettings
from app.config import Settings


class Closable(Protocol):
    async def aclose(self) -> None: ...


@dataclass
class Running:
    """What the server started: the loops, and each runner with the setter that hands it work."""

    stop: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    wired: list[tuple[Callable[[Any], None], Closable]] = field(default_factory=list)


def _wire(running: Running, sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    """Makes the runners and hands each one to the part that queues its work."""
    driver = current_driver()
    compute = ComputeSettings()
    functions = GoogleFunctionsSettings()
    running.wired = [
        (google_functions_handoff.set_runner, GoogleRunner(sessions, driver, functions)),
        (google_gen1_handoff.set_runner, Gen1Runner(sessions, driver, functions)),
        (amazon_functions_execute.set_executor, Executor(sessions, driver, compute)),
        (amazon_containers_jobs.set_watcher, TaskWatcher(sessions, driver)),
        (azure_pipelines_run.use_runner, AzureRunner(sessions, driver, AzurePipelinesSettings())),
        (
            azure_registry_runs.use_runner,
            RunRunner(sessions, driver, azure_registry_calls.settings()),
        ),
        (set_runtime, Runtime(driver, compute, ContainerSettings().container_files_dir)),
    ]
    for setter, runner in running.wired:
        setter(runner)


def _loops(
    running: Running, sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    compute = ComputeSettings()
    if not compute.functions_enabled:
        return
    worker = amazon_async_worker.run_forever(sessions, settings, running.stop)
    running.tasks.append(asyncio.create_task(worker))
    if compute.functions_event_sources_enabled:
        running.tasks.append(
            asyncio.create_task(
                amazon_event_poller.run_forever(
                    sessions, settings, compute.functions_event_poll_seconds, running.stop
                )
            )
        )


async def start(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> Running:
    """Called once by the server, before it serves. Nothing starts if containers are off."""
    running = Running()
    if not ContainerSettings().cloud_run_containers:
        return running
    _wire(running, sessions, settings)
    _loops(running, sessions, settings)
    return running


async def stop(running: Running) -> None:
    """Called once by the server, when it stops: the loops end, then each runner is closed."""
    running.stop.set()
    await asyncio.gather(*running.tasks, return_exceptions=True)
    for setter, runner in reversed(running.wired):
        setter(None)
        await runner.aclose()
    if running.wired:
        await close_driver()

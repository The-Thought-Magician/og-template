"""The build runner when the world moves under it: a build whose row is removed or ended by someone
else during a step, a run cancelled from outside, and a build on a server with no files folder.

The fake driver of the runner's database tests is used, with a hook that runs inside a step, so each
change happens at the moment the runner is busy.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.compute.tables_google_functions import GoogleBuild
from app.cloud.containers import ContainerSettings
from tests.cloud.containers_support import settings as container_settings
from tests.cloud.test_compute_google_runner_db import (
    STEP,
    FakeDriver,
    make_runner,
    outcome,
    queue,
)

Hook = Callable[[], Awaitable[None]]


@dataclass
class HookDriver(FakeDriver):
    """A fake driver that awaits a hook before each step runs."""

    hook: Hook | None = None

    async def run_job(self, spec: Any, timeout_s: int = 300) -> Any:
        if self.hook is not None:
            await self.hook()
        return await super().run_job(spec, timeout_s)


async def _row_of(cloud: FastAPI, build_id: str) -> GoogleBuild | None:
    async with cloud.state.sessions.begin() as session:
        return await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))


@pytest.fixture
def limits(tmp_path: Any) -> ContainerSettings:
    return container_settings(container_files_dir=str(tmp_path), container_max_copy_mb=1)


async def test_a_build_whose_row_is_removed_during_a_step_ends_without_a_fault(
    cloud: FastAPI, limits: ContainerSettings
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})

    async def remove_the_row() -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
            assert row is not None
            await session.delete(row)

    driver = HookDriver(limits, hook=remove_the_row)
    await make_runner(cloud, driver).run(build_id)
    assert len(driver.specs) == 1
    assert await _row_of(cloud, build_id) is None


async def test_a_build_ended_by_another_path_during_a_step_keeps_that_status(
    cloud: FastAPI, limits: ContainerSettings
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})

    async def end_the_build() -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
            assert row is not None
            row.status = "CANCELLED"

    driver = HookDriver(limits, hook=end_the_build)
    await make_runner(cloud, driver).run(build_id)
    status, _, _ = await outcome(cloud, build_id)
    assert status == "CANCELLED"


async def test_a_run_cancelled_from_outside_is_not_recorded_as_a_fault(
    cloud: FastAPI, limits: ContainerSettings
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()

    driver = HookDriver(limits, hook=hang)
    task = asyncio.create_task(make_runner(cloud, driver).run(build_id))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    status, _, _ = await outcome(cloud, build_id)
    assert status == "WORKING"


async def test_a_build_on_a_server_with_no_files_folder_fails_before_it_unpacks(
    cloud: FastAPI,
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    driver = FakeDriver(container_settings(container_files_dir=""))
    await make_runner(cloud, driver).run(build_id)
    status, _, _ = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert driver.specs == []

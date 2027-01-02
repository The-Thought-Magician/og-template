"""The 1st gen runner's own life: a run started in the background, a wait that returns when a run
ends or after its time, a stop that cancels a box still running, a source with too many top-level
entries, a volume that cannot be removed, a folder that cannot be made, and a run whose end cannot
be recorded. The driver is the fake of the HTTP tests; no container runs."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from sqlalchemy import update

from app.cloud.compute import google_functions_runner as gr
from app.cloud.compute import google_gen1_runner as gen1_runner
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.tables_google_functions import CloudFunctionUpload
from app.cloud.containers import ContainerDriver, ContainerError, copying
from app.cloud.containers.driver import JobResult

from .containers_support import make_tar
from .containers_support import settings as container_settings
from .test_compute_google_gen1_http import FakeDriver
from .test_compute_google_gen1_runner import TOKEN, outcome, runner, runtimes, seed
from .test_topics_google import app  # noqa: F401


class Stuck(FakeDriver):
    """A driver whose box never ends, until it is cancelled."""

    def __init__(self, settings: Any, result: JobResult) -> None:
        super().__init__(settings, result)
        self.started = asyncio.Event()
        self.cancelled = False

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return self.result


async def test_a_run_started_in_the_background_ends_and_wait_returns_at_its_end(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app)
    gen = runner(app, tmp_path)
    gen.start(run_id)
    await asyncio.wait_for(gen.wait(run_id, 30), 30)
    assert await outcome(app, run_id) == ("SUCCESS", "")


async def test_a_wait_for_a_run_that_does_not_end_returns_after_its_time_and_leaves_it_queued(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app)
    await asyncio.wait_for(runner(app, tmp_path).wait(run_id, 0.01), 30)
    assert await outcome(app, run_id) == ("QUEUED", "")


async def test_a_wait_for_a_run_that_has_ended_returns_at_once(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app)
    gen = runner(app, tmp_path)
    await gen.run(run_id)
    await asyncio.wait_for(gen.wait(run_id, 60), 5)


async def test_a_stop_cancels_a_box_that_is_still_running(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app, state="ACTIVE", kind="call")
    driver = Stuck(container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False))
    gen = Gen1Runner(app.state.sessions, cast(ContainerDriver, driver), runtimes())
    gen.start(run_id)
    await asyncio.wait_for(driver.started.wait(), 30)
    await gen.aclose()
    assert driver.cancelled is True


async def test_a_run_whose_end_cannot_be_recorded_is_logged_and_not_raised(
    app: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def down(self: Gen1Runner, *args: object) -> None:
        raise RuntimeError("the database is down")

    monkeypatch.setattr(Gen1Runner, "_finish", down)
    run_id = await seed(app)
    await runner(app, tmp_path).run(run_id)
    assert "could not be recorded" in caplog.text


async def test_a_run_that_is_never_found_is_looked_for_in_full_and_then_left(
    app: Any, tmp_path: Any
) -> None:
    sleeps: list[float] = []

    async def nap(seconds: float) -> None:
        sleeps.append(seconds)

    driver = FakeDriver(
        container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False)
    )
    gen = Gen1Runner(app.state.sessions, cast(ContainerDriver, driver), runtimes(), sleep=nap)
    await gen.run("no-such-run")
    assert sleeps == [gr.START_WAIT] * gr.START_TRIES


async def test_a_source_with_more_top_entries_than_the_machine_takes_fails_with_its_sentence(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app)
    many = make_tar([(f"f{i}.py", "file", b"x") for i in range(gr.TOP_ENTRIES_MAX + 1)])
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(CloudFunctionUpload)
            .where(CloudFunctionUpload.token == TOKEN)
            .values(data=many, size=len(many))
        )
    await runner(app, tmp_path).run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", gen1_runner.TOO_MANY)


async def test_a_volume_that_cannot_be_removed_does_not_fail_the_run(
    app: Any, tmp_path: Any
) -> None:
    class NoRemove(FakeDriver):
        async def volume_remove(self, name: str) -> None:
            raise ContainerError("The volume is busy.")

    run_id = await seed(app)
    driver = NoRemove(
        container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False)
    )
    gen = Gen1Runner(app.state.sessions, cast(ContainerDriver, driver), runtimes())
    await gen.run(run_id)
    assert await outcome(app, run_id) == ("SUCCESS", "")


async def test_a_run_with_no_files_folder_fails_with_the_sentence_for_it(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app)
    driver = FakeDriver(container_settings(container_files_dir=""), JobResult(0, "", False))
    gen = Gen1Runner(app.state.sessions, cast(ContainerDriver, driver), runtimes())
    await gen.run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", copying.OFF)


async def test_a_run_that_already_has_an_end_keeps_the_first_one(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app)
    gen = runner(app, tmp_path)
    await gen.run(run_id)
    await gen._finish(run_id, "FAILURE", "", "a later end")
    assert await outcome(app, run_id) == ("SUCCESS", "")

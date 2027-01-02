"""The Cloud Build runner over the database: a build's source is unpacked, its steps run in order in
a fake driver's boxes, and each end (success, failure, time limit, cancel, a fault) is kept on its
row. The clock and the pauses are fakes, so no time passes and no container runs."""

from __future__ import annotations

import gzip
import io
import tarfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import google_functions_handoff
from app.cloud.compute import google_functions_runner as runner_mod
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.google_functions_runner import GoogleRunner
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import GoogleBuild
from app.cloud.containers import ContainerError, ContainerSettings
from app.cloud.containers.driver import ContainerDriver, JobResult

from .containers_support import settings as container_settings

NOW = datetime(2026, 1, 1, tzinfo=UTC)
STEP = {"name": "alpine:3.20", "args": ["echo", "hi"]}


def archive(files: dict[str, bytes], gz: bool = True) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    return gzip.compress(raw) if gz else raw


@dataclass
class FakeDriver:
    """A driver whose boxes run `results` in order. It records each volume, copy and spec."""

    settings: ContainerSettings
    results: list[JobResult] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    copies: list[tuple[str, str, str, str]] = field(default_factory=list)
    specs: list[Any] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    fail_create: str = ""
    fail_copy: str = ""
    fail_run: bool = False
    on_run: Any = None

    async def volume_create(self, name: str, size_mb: int) -> None:
        if self.fail_create:
            raise ContainerError(self.fail_create)
        self.volumes.append(name)

    async def volume_copy_in(self, volume: str, source: str, dest: str, image: str) -> None:
        if self.fail_copy:
            raise ContainerError(self.fail_copy)
        self.copies.append((volume, source, dest, image))

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        if self.fail_run:
            raise RuntimeError("driver broke")
        self.specs.append(spec)
        if self.on_run is not None:
            self.on_run()
        return self.results.pop(0) if self.results else JobResult(0, "ok\n", False)

    async def volume_remove(self, name: str) -> None:
        self.removed.append(name)
        raise ContainerError("the volume is busy")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def no_pause(seconds: float) -> None:
    return None


@pytest.fixture
def limits(tmp_path: Any) -> ContainerSettings:
    return container_settings(container_files_dir=str(tmp_path), container_max_copy_mb=1)


@pytest.fixture
def driver(limits: ContainerSettings) -> FakeDriver:
    return FakeDriver(limits)


async def queue(
    cloud: FastAPI,
    steps: list[dict[str, Any]],
    files: dict[str, bytes] | None = None,
    body: dict[str, Any] | None = None,
    cancel: bool = False,
    raw: bytes | None = None,
) -> str:
    """A queued build of the project `p1`. Its source is the archive of `files`, or `raw` as it is,
    and no source at all when neither is given."""
    build_id = uuid.uuid4().hex
    token = uuid.uuid4().hex
    build = {"steps": steps, **(body or {})}
    if files is not None:
        build["source"] = {"storageSource": {"object": token}}
    async with cloud.state.sessions.begin() as session:
        if files is not None:
            await store.new_upload(session, token, "p1", "global", NOW)
            await store.set_upload_data(
                session, token, raw if raw is not None else archive(files or {})
            )
        await store.new_build(session, "p1", "global", build_id, build, NOW)
        await store.new_operation(
            session, "cloudbuild", x.operation_name("p1", "global", build_id), {}, NOW
        )
        if cancel:
            row = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
            assert row is not None
            row.cancel_requested = True
    return build_id


def make_runner(
    cloud: FastAPI, driver: FakeDriver, clock: Clock | None = None, **settings: Any
) -> GoogleRunner:
    return GoogleRunner(
        cloud.state.sessions,
        cast(ContainerDriver, driver),
        GoogleFunctionsSettings(**settings),
        clock=clock or Clock(),
        sleep=no_pause,
    )


async def outcome(cloud: FastAPI, build_id: str) -> tuple[str, str, str]:
    """The build's status, the message its operation keeps, and its log."""
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
        assert row is not None
        op = await store.operation_row(
            session, "cloudbuild", x.operation_name("p1", "global", build_id)
        )
        message = str((op.error or {}).get("message", "")) if op is not None else ""
        return row.status, message, row.logs or ""


async def test_a_build_unpacks_its_source_runs_each_step_and_succeeds(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    build_id = await queue(cloud, [STEP, {"name": "alpine:3.20", "args": ["ls"]}], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, _, logs = await outcome(cloud, build_id)
    assert status == "SUCCESS"
    assert "Step #2" in logs
    assert len(driver.specs) == 2
    assert driver.copies and driver.copies[0][2] == "a.txt"
    assert driver.removed, "the build's volume is removed even when its removal fails"


async def test_a_build_without_steps_fails_at_once(cloud: FastAPI, driver: FakeDriver) -> None:
    build_id = await queue(cloud, [], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, message, _ = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert "no steps" in message
    assert not driver.specs


async def test_a_build_whose_source_is_gone_fails(cloud: FastAPI, driver: FakeDriver) -> None:
    build_id = await queue(cloud, [STEP], None)
    await make_runner(cloud, driver).run(build_id)
    status, message, _ = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert "source archive is gone" in message


async def test_a_step_that_exits_with_an_error_fails_the_build(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    driver.results = [JobResult(3, "boom\n", False)]
    build_id = await queue(cloud, [STEP, STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, _, logs = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert "exited with code 3" in logs
    assert len(driver.specs) == 1


async def test_a_step_past_its_time_limit_times_the_build_out(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    driver.results = [JobResult(None, "", True)]
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, _, logs = await outcome(cloud, build_id)
    assert status == "TIMEOUT"
    assert "stopped" in logs


async def test_the_build_time_limit_ends_the_build_between_steps(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    clock = Clock()
    driver.on_run = lambda: setattr(clock, "now", 100.0)
    build_id = await queue(cloud, [STEP, STEP], {"a.txt": b"x"}, body={"timeout": "1s"})
    await make_runner(cloud, driver, clock).run(build_id)
    status, _, _ = await outcome(cloud, build_id)
    assert status == "TIMEOUT"
    assert len(driver.specs) == 1


async def test_a_cancel_asked_before_a_step_cancels_the_build(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"}, cancel=True)
    await make_runner(cloud, driver).run(build_id)
    status, _, _ = await outcome(cloud, build_id)
    assert status == "CANCELLED"
    assert not driver.specs


async def test_a_source_the_driver_cannot_take_fails_the_build(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    driver.fail_create = "no room for a volume"
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, message, _ = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert "no room for a volume" in message
    driver.fail_create = ""
    driver.fail_copy = "copy refused"
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    assert (await outcome(cloud, build_id))[0] == "FAILURE"


async def test_a_source_that_is_not_an_archive_fails_the_build(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    build_id = await queue(cloud, [STEP], {}, raw=b"not a tar at all")
    await make_runner(cloud, driver).run(build_id)
    assert (await outcome(cloud, build_id))[0] == "FAILURE"


async def test_a_source_with_too_many_top_entries_fails_the_build(
    cloud: FastAPI, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_mod, "TOP_ENTRIES_MAX", 1)
    build_id = await queue(cloud, [STEP], {"a.txt": b"x", "b.txt": b"y"})
    await make_runner(cloud, driver).run(build_id)
    status, _, logs = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert not driver.specs


async def test_a_step_variable_without_equals_fails_the_build(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    build_id = await queue(cloud, [{"name": "alpine:3.20", "env": ["NOEQUALS"]}], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, _, logs = await outcome(cloud, build_id)
    assert status == "FAILURE"
    assert "KEY=VALUE" in logs


async def test_a_fault_in_the_driver_is_kept_as_an_internal_error(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    driver.fail_run = True
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    status, _, _ = await outcome(cloud, build_id)
    assert status == "INTERNAL_ERROR"


async def test_a_fault_that_cannot_be_kept_is_only_logged(
    cloud: FastAPI, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver.fail_run = True
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    runner = make_runner(cloud, driver)

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(runner, "_finish", broken)
    await runner.run(build_id)
    assert (await outcome(cloud, build_id))[0] == "WORKING", "the row could not be ended"


async def test_a_build_that_is_not_there_or_not_queued_is_left_alone(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    await make_runner(cloud, driver).run("no-such-build")
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    await make_runner(cloud, driver).run(build_id)
    await make_runner(cloud, driver).run(build_id)
    assert len(driver.specs) == 1


async def test_a_start_is_run_in_the_background_and_closed_with_the_runner(
    cloud: FastAPI, driver: FakeDriver
) -> None:
    build_id = await queue(cloud, [STEP], {"a.txt": b"x"})
    runner = make_runner(cloud, driver)
    runner.start(build_id)
    await runner.aclose()
    assert runner._tasks == set()


def test_a_build_is_refused_before_it_is_kept_when_no_runner_is_set() -> None:
    google_functions_handoff.set_runner(None)
    with pytest.raises(Refused) as refused:
        google_functions_handoff.handoff("build-1")
    assert refused.value.status == 400

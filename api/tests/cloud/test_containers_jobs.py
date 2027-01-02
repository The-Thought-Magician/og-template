"""Waiting for a container's exit code, and one-off jobs with a time limit, through the fake
socket."""

import pytest

from app.cloud.containers import (
    ContainerError,
    ContainerRefused,
    ContainerSpec,
    ContainerTimeout,
    JobResult,
)
from app.cloud.containers.client import OFF
from app.cloud.containers.driver import NO_EXIT_CODE, NOT_FOUND, NOT_OURS

from .containers_support import FakeDocker, driver


def spec(name: str = "job", **kw: object) -> ContainerSpec:
    fields: dict = {
        "name": name,
        "image": "alpine:3.20",
        "memory_mb": 256,
        "cpus": 0.5,
        "pids": 64,
        "disk_mb": 512,
    }
    fields.update(kw)
    return ContainerSpec(**fields)


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


async def test_wait_returns_the_exit_code_and_marks_the_container_stopped(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.wait_code = 7
    assert await d.wait(started.id) == 7
    assert fake.containers[started.id]["running"] is False
    assert any(path.endswith("/wait") for _, path in fake.calls)


async def test_wait_past_the_limit_says_the_container_is_still_running(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.wait_hang = True
    with pytest.raises(ContainerTimeout, match="still running"):
        await d.wait(started.id, timeout_s=5)


async def test_wait_needs_a_time_limit_in_range_and_sends_nothing_if_not(fake: FakeDocker) -> None:
    d = driver(fake)
    with pytest.raises(ContainerError, match="time in seconds"):
        await d.wait("ourcloud-x", timeout_s=0)
    with pytest.raises(ContainerError, match="time in seconds"):
        await d.wait("ourcloud-x", timeout_s=3601)
    assert fake.calls == []


async def test_wait_without_an_exit_code_is_a_plain_sentence(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.fail["/wait"] = (200, "odd answer")
    with pytest.raises(ContainerError) as caught:
        await d.wait(started.id)
    assert caught.value.message == NO_EXIT_CODE


async def test_wait_on_a_container_not_ours_is_refused_before_the_wait(fake: FakeDocker) -> None:
    cid = fake.add_container("mine", {}, running=True)
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake).wait(cid)
    assert caught.value.message == NOT_OURS
    assert not any(path.endswith("/wait") for _, path in fake.calls)


async def test_wait_on_a_missing_container_is_a_plain_sentence(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError) as caught:
        await driver(fake).wait("ourcloud-gone")
    assert caught.value.message == NOT_FOUND


async def test_wait_refused_when_containers_are_off(fake: FakeDocker) -> None:
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake, cloud_run_containers=False).wait("ourcloud-x")
    assert caught.value.message == OFF
    assert fake.calls == []


async def test_a_job_runs_and_is_removed_with_its_network(fake: FakeDocker) -> None:
    d = driver(fake)
    result = await d.run_job(spec(command=("echo", "hi")))
    assert result == JobResult(exit_code=0, output="log line\n", timed_out=False)
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_job_reports_its_own_exit_code(fake: FakeDocker) -> None:
    fake.wait_code = 3
    result = await driver(fake).run_job(spec(command=("false",)))
    assert result.exit_code == 3
    assert result.timed_out is False


async def test_a_job_past_its_time_limit_is_stopped_then_removed(fake: FakeDocker) -> None:
    fake.wait_hang = True
    result = await driver(fake).run_job(spec(command=("sleep", "999")), timeout_s=5)
    assert result == JobResult(exit_code=None, output="log line\n", timed_out=True)
    assert any(path.endswith("/stop") for _, path in fake.calls)
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_job_with_a_bad_time_limit_sends_nothing(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="time in seconds"):
        await driver(fake).run_job(spec(), timeout_s=0)
    assert fake.calls == []


async def test_a_job_that_cannot_start_leaves_nothing_behind(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="not on this machine"):
        await driver(fake).run_job(spec(image="nope:1"))
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_job_is_removed_even_when_its_logs_cannot_be_read(fake: FakeDocker) -> None:
    fake.fail["/logs"] = (500, "broken")
    with pytest.raises(ContainerError, match="read the logs"):
        await driver(fake).run_job(spec())
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_job_refused_when_containers_are_off(fake: FakeDocker) -> None:
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake, cloud_run_containers=False).run_job(spec())
    assert caught.value.message == OFF
    assert fake.calls == []

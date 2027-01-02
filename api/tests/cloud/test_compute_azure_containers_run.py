"""The glue to the container driver, and the host ports and secrets of the stores. A fake driver
stands in for Docker."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from app.cloud.call import Refused
from app.cloud.compute import azure_containers_run as run
from app.cloud.compute.azure_containers_store import seal, take_ports, unseal
from app.cloud.containers import (
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
    Started,
)
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND


class FakeDriver:
    """Keeps containers in a dict by driver name. Each call is recorded, so a test can see what was
    asked."""

    def __init__(self, on: bool = True) -> None:
        self.settings = ContainerSettings(_env_file=None, cloud_run_containers=on)  # pyright: ignore[reportCallIssue]
        self.containers: dict[str, bool] = {}
        self.calls: list[tuple[Any, ...]] = []

    async def inspect(self, ref: str) -> dict[str, Any]:
        self.calls.append(("inspect", ref))
        if ref not in self.containers:
            raise ContainerError(NOT_FOUND)
        return {"running": self.containers[ref]}

    async def run(self, spec: ContainerSpec) -> Started:
        name = self.settings.container_name_prefix + spec.name
        self.calls.append(("run", name))
        self.containers[name] = True
        return Started(id="c1", name=name, network=f"{name}-net", ports=dict(spec.ports))

    async def start(self, ref: str) -> None:
        self.calls.append(("start", ref))
        self.containers[ref] = True

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))
        self.containers[ref] = False

    async def remove(self, ref: str) -> None:
        self.calls.append(("remove", ref))
        self.containers.pop(ref, None)

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", name, size_mb))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))

    async def logs(self, ref: str, tail: int = 200) -> str:
        self.calls.append(("logs", ref, tail))
        return f"log of {ref}"


@pytest.fixture
def fake() -> Iterator[FakeDriver]:
    driver = FakeDriver()
    run.use_driver(driver)  # type: ignore[arg-type]
    yield driver
    run.use_driver(None)


def spec_named(name: str) -> ContainerSpec:
    return ContainerSpec(name=name, image="alpine:3", memory_mb=64, cpus=0.1, pids=8, disk_mb=64)


async def test_live_state_reads_absent_running_and_stopped(fake: FakeDriver) -> None:
    assert await run.live_state("ourcloud-web") == run.ABSENT
    fake.containers["ourcloud-web"] = True
    assert await run.live_state("ourcloud-web") == run.RUNNING
    fake.containers["ourcloud-web"] = False
    assert await run.live_state("ourcloud-web") == run.STOPPED


async def test_live_state_is_unknown_with_containers_off() -> None:
    off = FakeDriver(on=False)
    run.use_driver(off)  # type: ignore[arg-type]
    try:
        assert await run.live_state("ourcloud-web") == run.UNKNOWN
        assert off.calls == []
    finally:
        run.use_driver(None)


async def test_bring_up_runs_an_absent_container_and_makes_its_volumes(fake: FakeDriver) -> None:
    plan = run.Plan(spec=spec_named("web"), volumes={"web-data": 1024})
    assert await run.bring_up(plan) == "ourcloud-web"
    assert ("volume_create", "web-data", 1024) in fake.calls
    assert ("run", "ourcloud-web") in fake.calls


async def test_bring_up_starts_a_stopped_container_without_a_new_run(fake: FakeDriver) -> None:
    fake.containers["ourcloud-web"] = False
    await run.bring_up(run.Plan(spec=spec_named("web"), volumes={}))
    assert ("start", "ourcloud-web") in fake.calls
    assert not any(call[0] == "run" for call in fake.calls)


async def test_bring_up_leaves_a_running_container_alone(fake: FakeDriver) -> None:
    fake.containers["ourcloud-web"] = True
    await run.bring_up(run.Plan(spec=spec_named("web"), volumes={}))
    assert [call[0] for call in fake.calls] == ["inspect"]


async def test_bring_up_refuses_with_containers_off() -> None:
    run.use_driver(FakeDriver(on=False))  # type: ignore[arg-type]
    try:
        with pytest.raises(Refused) as caught:
            await run.bring_up(run.Plan(spec=spec_named("web"), volumes={}))
        assert "CLOUD_RUN_CONTAINERS" in caught.value.message
    finally:
        run.use_driver(None)


async def test_stop_acts_only_on_a_running_container(fake: FakeDriver) -> None:
    await run.stop("ourcloud-web")
    assert not any(call[0] == "stop" for call in fake.calls)
    fake.containers["ourcloud-web"] = True
    await run.stop("ourcloud-web")
    assert ("stop", "ourcloud-web") in fake.calls


async def test_remove_skips_an_absent_container_and_a_missing_volume(fake: FakeDriver) -> None:
    async def gone(name: str) -> None:
        raise ContainerError(NO_VOLUME)

    fake.volume_remove = gone  # type: ignore[method-assign]
    await run.remove("ourcloud-web", ["web-data"])
    assert not any(call[0] == "remove" for call in fake.calls)


async def test_remove_refuses_another_volume_error(fake: FakeDriver) -> None:
    async def broken(name: str) -> None:
        raise ContainerError("The volume is in use.")

    fake.volume_remove = broken  # type: ignore[method-assign]
    with pytest.raises(Refused) as caught:
        await run.remove("ourcloud-web", ["web-data"])
    assert caught.value.status == 409


async def test_driver_errors_become_the_cloud_refusal() -> None:
    async def refused() -> None:
        raise ContainerRefused("Containers are off.")

    async def failed() -> None:
        raise ContainerError("The socket did not answer.")

    with pytest.raises(Refused) as bad:
        await run.driver_call(refused())
    assert bad.value.status == 400
    with pytest.raises(Refused) as worse:
        await run.driver_call(failed())
    assert worse.value.status == 409


def test_take_ports_gives_the_lowest_free_ports_and_refuses_when_full() -> None:
    settings = ContainerSettings(_env_file=None, container_port_min=20000, container_port_max=20002)  # pyright: ignore[reportCallIssue]
    used = {20000}
    assert take_ports(used, [80, 443], settings) == {"80": 20001, "443": 20002}
    assert used == {20000, 20001, 20002}
    with pytest.raises(Refused) as caught:
        take_ports(used, [8080], settings)
    assert caught.value.code == "QuotaExceeded"


def secrets_of(key: str) -> SimpleNamespace:
    return SimpleNamespace(cloud_secret=SecretStr(key))


def test_seal_and_unseal_round_trip_and_empty_needs_no_key() -> None:
    settings = secrets_of("k" * 40)
    sealed = seal(settings, {"TOKEN": "s3cret"})  # type: ignore[arg-type]
    assert "s3cret" not in sealed
    assert unseal(settings, sealed) == {"TOKEN": "s3cret"}  # type: ignore[arg-type]
    assert seal(SimpleNamespace(cloud_secret=None), {}) == ""  # type: ignore[arg-type]
    assert unseal(SimpleNamespace(cloud_secret=None), "") == {}  # type: ignore[arg-type]


def test_unseal_with_another_key_is_refused() -> None:
    sealed = seal(secrets_of("a" * 40), {"TOKEN": "x"})  # type: ignore[arg-type]
    with pytest.raises(Refused) as caught:
        unseal(secrets_of("b" * 40), sealed)  # type: ignore[arg-type]
    assert caught.value.status == 503


def test_seal_without_a_secret_is_refused_plainly() -> None:
    with pytest.raises(Refused) as caught:
        seal(SimpleNamespace(cloud_secret=None), {"TOKEN": "x"})  # type: ignore[arg-type]
    assert caught.value.status == 503

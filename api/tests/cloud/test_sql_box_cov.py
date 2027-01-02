"""The box of the SQL parts: each call of the container driver, and each refusal of it turned into
a Refused the cloud can show, and a container's state read as running or not."""

from dataclasses import dataclass, field
from typing import cast

import pytest

from app.cloud.call import Refused
from app.cloud.containers.driver import ContainerDriver
from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.sql import box


@dataclass
class Driver:
    """Records each call. `fail` is raised by every call, and `info` is what inspect answers."""

    calls: list[str] = field(default_factory=list)
    fail: Exception | None = None
    info: dict[str, object] = field(default_factory=dict)

    def _answer(self, call: str) -> None:
        self.calls.append(call)
        if self.fail is not None:
            raise self.fail

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self._answer(f"stop {ref}")

    async def start(self, ref: str) -> None:
        self._answer(f"start {ref}")

    async def remove(self, ref: str) -> None:
        self._answer(f"remove {ref}")

    async def volume_remove(self, name: str) -> None:
        self._answer(f"volume_remove {name}")

    async def inspect(self, ref: str) -> dict[str, object]:
        self._answer(f"inspect {ref}")
        return self.info


def over(driver: Driver) -> box.Box:
    return box.Box(cast(ContainerDriver, driver))


async def test_the_box_passes_stop_start_remove_and_volume_removal_to_the_driver() -> None:
    driver = Driver()
    container = over(driver)
    await container.stop("c1")
    await container.start("c1")
    await container.remove("c1")
    await container.volume_remove("v1")
    assert driver.calls == ["stop c1", "start c1", "remove c1", "volume_remove v1"]


@pytest.mark.parametrize("action", ["stop", "start", "remove", "volume_remove"])
async def test_a_refusal_of_the_driver_reaches_the_cloud_as_not_supported(action: str) -> None:
    container = over(Driver(fail=ContainerRefused("The memory would pass the limit.")))
    with pytest.raises(Refused) as caught:
        await getattr(container, action)("x")
    assert caught.value.code == "NotSupported"
    assert "memory would pass" in str(caught.value)


@pytest.mark.parametrize("action", ["stop", "start", "remove", "volume_remove"])
async def test_a_failure_of_the_driver_reaches_the_cloud_as_invalid_parameter(action: str) -> None:
    container = over(Driver(fail=ContainerError("No such volume.")))
    with pytest.raises(Refused) as caught:
        await getattr(container, action)("x")
    assert caught.value.code == "InvalidParameterValue"


async def test_a_container_is_running_only_when_its_state_says_so() -> None:
    assert await over(Driver(info={"State": {"Running": True}})).running("c1") is True
    assert await over(Driver(info={"State": {"Running": False}})).running("c1") is False
    assert await over(Driver(info={})).running("c1") is False


async def test_a_container_the_driver_does_not_know_is_not_running() -> None:
    unknown = Driver(fail=ContainerRefused("No such container."))
    assert await over(unknown).running("c1") is False

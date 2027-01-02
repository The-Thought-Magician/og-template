"""The glue to the container driver, for the paths the other run tests do not reach: the driver
built on first use, a live state that the driver cannot read, and the removal of a running
container."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_containers_run as run
from app.cloud.containers import ContainerDriver, ContainerError
from tests.cloud.test_compute_azure_containers_run import (  # noqa: F401 (the fixture is used by name)
    FakeDriver,
    fake,
)


def test_the_driver_is_built_on_first_use_and_then_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "_driver", None)
    first = run.driver()
    assert isinstance(first, ContainerDriver)
    assert run.driver() is first


async def test_a_state_the_driver_cannot_read_is_refused_with_its_message(
    fake: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(ref: str) -> dict[str, bool]:
        raise ContainerError("the daemon is not answering")

    monkeypatch.setattr(fake, "inspect", unreadable)
    with pytest.raises(Refused) as caught:
        await run.live_state("web")
    assert caught.value.code == "OperationNotAllowed"
    assert caught.value.status == 409
    assert caught.value.message == "the daemon is not answering"


async def test_removing_a_running_container_removes_it_and_its_volumes(
    fake: FakeDriver,
) -> None:
    fake.containers["web"] = True
    await run.remove("web", ["web-data"])
    assert ("remove", "web") in fake.calls
    assert ("volume_remove", "web-data") in fake.calls
    assert fake.containers == {}

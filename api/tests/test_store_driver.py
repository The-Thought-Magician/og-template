"""The store's driver: the calls match the shared driver, a missing container or volume is not a
failure,
and a driver's plain sentence is shown while any other error is hidden. No Docker, no database."""

import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND, ContainerDriver
from app.cloud.containers.errors import ContainerError
from app.store import driver, lifecycle
from app.store.driver import OFF, Driver, OffDriver, remove_if_there, volume_remove_if_there
from app.store.refusal import Refused
from app.store.tables_store import StoreApp

PROTOCOL_CALLS = [
    "run",
    "stop",
    "start",
    "remove",
    "inspect",
    "image_pull",
    "volume_create",
    "volume_remove",
    "network_create",
    "network_remove",
    "write_file",
]


class Gone:
    """A driver whose remove and volume_remove find nothing, as the shared driver answers."""

    def __init__(self, message: str) -> None:
        self.message = message
        self.calls: list[str] = []

    async def remove(self, ref: str) -> None:
        self.calls.append(ref)
        raise ContainerError(self.message)

    async def volume_remove(self, name: str) -> None:
        self.calls.append(name)
        raise ContainerError(self.message)


def as_driver(fake: Gone) -> Driver:
    """The fake answers the calls the helpers make; the type checker needs the full driver."""
    return cast(Driver, fake)


def test_the_store_calls_are_the_shared_driver_calls() -> None:
    for name in PROTOCOL_CALLS:
        assert hasattr(ContainerDriver, name), name
        assert name in Driver.__dict__ or hasattr(Driver, name), name
    assert "volume_create" in Driver.__dict__ and "remove" in Driver.__dict__


async def test_removing_a_container_that_is_not_there_does_nothing() -> None:
    fake = Gone(NOT_FOUND)
    await remove_if_there(as_driver(fake), "ourcloud-store-listmonk-app")
    assert fake.calls == ["ourcloud-store-listmonk-app"]


async def test_removing_a_volume_that_is_not_there_does_nothing() -> None:
    await volume_remove_if_there(as_driver(Gone(NO_VOLUME)), "store-listmonk-data")


async def test_any_other_driver_refusal_is_still_raised() -> None:
    with pytest.raises(ContainerError, match="limit"):
        await remove_if_there(
            as_driver(Gone("Running this would pass the memory limit of this machine.")), "x"
        )
    with pytest.raises(ContainerError, match="limit"):
        await volume_remove_if_there(
            as_driver(Gone("Running this would pass the memory limit of this machine.")), "x"
        )


@pytest.mark.parametrize(
    "call",
    [
        lambda off: off.run(SimpleNamespace()),  # the spec is never read while containers are off
        lambda off: off.stop("x"),
        lambda off: off.start("x"),
        lambda off: off.remove("x"),
        lambda off: off.inspect("x"),
        lambda off: off.image_pull("x"),
        lambda off: off.volume_create("x", 1),
        lambda off: off.volume_remove("x"),
        lambda off: off.network_create("x"),
        lambda off: off.network_remove("x"),
        lambda off: off.write_file("x", "/a", "b"),
    ],
)
async def test_the_off_driver_refuses_every_call_with_one_sentence(
    call: Callable[..., Any],
) -> None:
    with pytest.raises(Refused) as caught:
        await call(OffDriver())
    assert caught.value.message == OFF
    assert caught.value.status == 503


class FakeSession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


def row() -> StoreApp:
    return StoreApp(
        id=uuid.uuid4(),
        slug="listmonk",
        name="Listmonk",
        status="installing",
        services=[],
        volumes=[],
        images=[],
        ports={},
        memory_mb=0,
    )


async def test_a_driver_sentence_is_shown_on_the_failed_row() -> None:
    target = row()

    async def work() -> None:
        raise ContainerError("The service is full. Stop an app first.")

    assert (
        await lifecycle._attempt(cast(AsyncSession, FakeSession()), target, "install", work)
        is False
    )
    assert target.status == "failed"
    assert target.last_error == "The service is full. Stop an app first."


async def test_any_other_error_is_hidden_behind_the_default_sentence() -> None:
    target = row()

    async def work() -> None:
        raise RuntimeError("docker said APP_SECRET=leaked")

    assert (
        await lifecycle._attempt(cast(AsyncSession, FakeSession()), target, "install", work)
        is False
    )
    assert target.last_error == lifecycle.UNKNOWN_FAILURE
    assert "leaked" not in target.last_error


def test_the_store_driver_module_has_the_refusal_sentence_for_containers_off() -> None:
    assert driver.OFF.startswith("Containers are off")

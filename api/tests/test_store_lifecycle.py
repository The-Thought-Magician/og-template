"""The store's actions on one install, with a fake driver and session. No Docker, no database."""

import dataclasses
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.containers.driver import Started
from app.cloud.containers.spec import ContainerSpec
from app.store import lifecycle, plan
from app.store.catalogue import App, find
from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp

KEY = "k" * 32


def _listed(slug: str) -> App:
    app = find(slug)
    assert app is not None
    return app


APP = _listed("listmonk")
assert APP is not None
RECIPE = Recipe(
    slug="listmonk",
    front="app",
    secrets=(Secret("APP_SECRET"), Secret("DB_PASSWORD")),
    services=(
        Service(
            name="app",
            image="listmonk/listmonk:v5.0.0",
            port=9000,
            volumes=(("data", "/data"),),
            secrets=("APP_SECRET", "DB_PASSWORD"),
            memory_mb=512,
        ),
        Service(
            name="db",
            image="postgres:16.4",
            volumes=(("db", "/var/lib/postgresql"),),
            secrets=("DB_PASSWORD",),
            memory_mb=256,
        ),
    ),
)


@pytest.fixture(autouse=True)
def no_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver's prefix is read from settings. These tests compare short names, so the prefix is
    empty here."""
    monkeypatch.setattr(plan, "prefix", lambda: "")


class FakeSession:
    def __init__(self) -> None:
        self.added: list[StoreApp] = []
        self.commits = 0
        self.rollbacks = 0
        self.fail_next_commit = False

    def add(self, row: StoreApp) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        if self.fail_next_commit:
            self.fail_next_commit = False
            raise IntegrityError("insert", {}, Exception("duplicate key"))
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class FakeDriver:
    def __init__(self, fail_on: str | None = None, health: list[str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_on = fail_on
        # The health states inspect reports, one per look. Healthy once they run out.
        self.health = list(health or [])

    async def _do(self, action: str, name: str) -> None:
        self.calls.append((action, name))
        if action == self.fail_on:
            # The message carries a secret on purpose: it must never reach the owner.
            raise RuntimeError("docker said APP_SECRET=leaked")

    async def run(self, spec: ContainerSpec) -> Started:
        await self._do("run", spec.name)
        return Started(id="id", name=spec.name, network=spec.network, ports=dict(spec.ports))

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        await self._do("stop", ref)

    async def start(self, ref: str) -> None:
        await self._do("start", ref)

    async def remove(self, ref: str) -> None:
        await self._do("remove", ref)

    async def inspect(self, ref: str) -> dict[str, Any]:
        await self._do("inspect", ref)
        return {"health": self.health.pop(0) if self.health else "healthy"}

    async def image_pull(self, ref: str) -> None:
        await self._do("pull", ref)

    async def volume_create(self, name: str, size_mb: int) -> None:
        await self._do("volume_create", name)

    async def volume_remove(self, name: str) -> None:
        await self._do("volume_remove", name)

    async def network_create(self, name: str) -> None:
        await self._do("network_create", name)

    async def network_remove(self, name: str) -> None:
        await self._do("network_remove", name)

    async def write_file(self, volume: str, path: str, content: str) -> None:
        await self._do("write_file", f"{volume}/{path}")


def settings(*, store_key: SecretStr | None = None) -> StoreSettings:
    return StoreSettings(store_enabled=True, store_key=store_key or SecretStr(KEY))


def app_row(
    status: str = "running",
    sealed: bool = True,
    memory: int = 768,
    updated_at: datetime | None = None,
) -> StoreApp:
    values = {"APP_SECRET": "s1", "DB_PASSWORD": "s2"}
    secrets = plan.seal_secrets(KEY, values) if sealed else None
    return StoreApp(
        id=uuid.uuid4(),
        slug="listmonk",
        name="Listmonk",
        status=status,
        services=plan.all_containers("listmonk", RECIPE),
        volumes=plan.all_volumes("listmonk", RECIPE),
        images=[service.image for service in RECIPE.services],
        ports={"app": 20000},
        memory_mb=memory,
        sealed_secrets=secrets,
        updated_at=updated_at or datetime.now(UTC),
    )


async def test_an_install_pulls_makes_volumes_and_runs_every_service() -> None:
    session, driver = FakeSession(), FakeDriver()
    row = await lifecycle.install(
        cast(AsyncSession, session), driver, APP, RECIPE, [], None, settings()
    )
    assert row.status == "running"
    assert row.last_error is None
    assert row.ports == {"app": 20000}
    assert session.added == [row]
    assert driver.calls[:2] == [("pull", "listmonk/listmonk:v5.0.0"), ("pull", "postgres:16.4")]
    assert ("network_create", "store-listmonk") in driver.calls
    assert ("volume_create", "store-listmonk-data") in driver.calls
    assert ("run", "store-listmonk-app") in driver.calls
    assert ("run", "store-listmonk-db") in driver.calls
    assert set(plan.open_secrets(KEY, row.sealed_secrets or "")) == {"APP_SECRET", "DB_PASSWORD"}


async def test_a_failed_step_is_saved_as_failed_with_a_plain_sentence() -> None:
    driver = FakeDriver("run")
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), driver, APP, RECIPE, [], None, settings()
    )
    assert row.status == "failed"
    assert row.last_error == lifecycle.UNKNOWN_FAILURE
    assert "APP_SECRET" not in (row.last_error or "")


async def test_an_install_is_refused_when_the_store_is_full() -> None:
    session = FakeSession()
    live = [app_row(status="stopped") for _ in range(3)]
    with pytest.raises(Refused, match="store is full"):
        await lifecycle.install(
            cast(AsyncSession, session), FakeDriver(), APP, RECIPE, live, None, settings()
        )
    assert session.added == []


async def test_a_second_live_install_of_the_same_app_is_refused_and_rolled_back() -> None:
    session = FakeSession()
    session.fail_next_commit = True
    with pytest.raises(Refused) as caught:
        await lifecycle.install(
            cast(AsyncSession, session), FakeDriver(), APP, RECIPE, [], None, settings()
        )
    assert caught.value.message == lifecycle.TAKEN
    assert session.rollbacks == 1


async def test_a_reinstall_reuses_the_kept_secrets() -> None:
    previous = app_row(status="removed")
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), FakeDriver(), APP, RECIPE, [], previous, settings()
    )
    assert plan.open_secrets(KEY, row.sealed_secrets or "")["APP_SECRET"] == "s1"


async def test_stop_then_start_move_every_container() -> None:
    session, driver = FakeSession(), FakeDriver()
    row = await lifecycle.stop(cast(AsyncSession, session), driver, app_row("running"))
    assert row.status == "stopped"
    assert [call for call in driver.calls if call[0] == "stop"] == [
        ("stop", "store-listmonk-db"),
        ("stop", "store-listmonk-app"),
    ]
    row = await lifecycle.start(cast(AsyncSession, session), driver, row, [], settings())
    assert row.status == "running"
    assert [call for call in driver.calls if call[0] == "start"] == [
        ("start", "store-listmonk-app"),
        ("start", "store-listmonk-db"),
    ]


async def test_stop_of_a_stopped_app_and_start_of_a_running_app_do_nothing() -> None:
    driver = FakeDriver()
    await lifecycle.stop(cast(AsyncSession, FakeSession()), driver, app_row("stopped"))
    await lifecycle.start(
        cast(AsyncSession, FakeSession()), driver, app_row("running"), [], settings()
    )
    assert driver.calls == []


async def test_a_busy_app_refuses_stop() -> None:
    with pytest.raises(Refused, match="busy"):
        await lifecycle.stop(cast(AsyncSession, FakeSession()), FakeDriver(), app_row("updating"))


async def test_stop_of_a_failed_app_is_refused() -> None:
    with pytest.raises(Refused, match="running app"):
        await lifecycle.stop(cast(AsyncSession, FakeSession()), FakeDriver(), app_row("failed"))


async def test_start_needs_room_for_the_memory_again() -> None:
    other = app_row("running", memory=4000)
    with pytest.raises(Refused, match="Not enough memory"):
        await lifecycle.start(
            cast(AsyncSession, FakeSession()), FakeDriver(), app_row("stopped"), [other], settings()
        )


async def test_remove_keeps_the_volumes_and_the_secrets() -> None:
    driver = FakeDriver()
    row = await lifecycle.remove(
        cast(AsyncSession, FakeSession()), driver, app_row("running"), erase_data=False
    )
    assert row.status == "removed"
    assert row.sealed_secrets is not None
    assert not [call for call in driver.calls if call[0] == "volume_remove"]


async def test_remove_with_erase_deletes_the_volumes_and_the_secrets() -> None:
    driver = FakeDriver()
    row = await lifecycle.remove(
        cast(AsyncSession, FakeSession()), driver, app_row("stopped"), erase_data=True
    )
    assert row.status == "removed"
    assert row.sealed_secrets is None
    assert [call for call in driver.calls if call[0] == "volume_remove"] == [
        ("volume_remove", "store-listmonk-data"),
        ("volume_remove", "store-listmonk-db"),
    ]


async def test_a_failed_remove_is_saved_as_failed() -> None:
    row = await lifecycle.remove(
        cast(AsyncSession, FakeSession()), FakeDriver("remove"), app_row(), erase_data=False
    )
    assert row.status == "failed"
    assert row.last_error == lifecycle.UNKNOWN_FAILURE


async def test_a_removed_app_cannot_be_removed_again() -> None:
    with pytest.raises(Refused, match="already removed") as caught:
        await lifecycle.remove(
            cast(AsyncSession, FakeSession()), FakeDriver(), app_row("removed"), erase_data=False
        )
    assert caught.value.status == 404


async def test_an_update_recreates_the_containers_and_keeps_a_stopped_app_stopped() -> None:
    newer = dataclasses.replace(
        RECIPE,
        services=(
            dataclasses.replace(RECIPE.services[0], image="listmonk/listmonk:v5.1.0"),
            RECIPE.services[1],
        ),
    )
    driver = FakeDriver()
    row = await lifecycle.update(
        cast(AsyncSession, FakeSession()), driver, app_row("stopped"), newer, [], settings()
    )
    assert row.status == "stopped"
    assert row.images == ["listmonk/listmonk:v5.1.0", "postgres:16.4"]
    assert ("pull", "listmonk/listmonk:v5.1.0") in driver.calls
    assert ("remove", "store-listmonk-app") in driver.calls
    assert ("run", "store-listmonk-db") in driver.calls
    assert driver.calls[-2:] == [("stop", "store-listmonk-db"), ("stop", "store-listmonk-app")]


async def test_an_update_of_a_running_app_leaves_it_running() -> None:
    running = app_row("running")
    row = await lifecycle.update(
        cast(AsyncSession, FakeSession()), FakeDriver(), running, RECIPE, [], settings()
    )
    assert row.status == "running"


async def test_an_update_without_kept_secrets_is_refused() -> None:
    with pytest.raises(Refused, match="secrets of this app are gone"):
        await lifecycle.update(
            cast(AsyncSession, FakeSession()),
            FakeDriver(),
            app_row("running", sealed=False),
            RECIPE,
            [],
            settings(),
        )


async def test_an_update_that_adds_a_port_is_refused_before_any_driver_call() -> None:
    session, driver = FakeSession(), FakeDriver()
    two_ports = dataclasses.replace(
        RECIPE,
        services=(RECIPE.services[0], dataclasses.replace(RECIPE.services[1], port=5432)),
    )
    with pytest.raises(Refused, match="cannot be updated in place") as caught:
        await lifecycle.update(
            cast(AsyncSession, session), driver, app_row("running"), two_ports, [], settings()
        )
    assert caught.value.status == 409
    assert driver.calls == []
    assert session.commits == 0


async def test_an_update_that_renames_a_volume_is_refused_before_any_driver_call() -> None:
    renamed = dataclasses.replace(
        RECIPE,
        services=(
            dataclasses.replace(RECIPE.services[0], volumes=(("files", "/data"),)),
            RECIPE.services[1],
        ),
    )
    driver = FakeDriver()
    with pytest.raises(Refused, match="cannot be updated in place"):
        await lifecycle.update(
            cast(AsyncSession, FakeSession()), driver, app_row("running"), renamed, [], settings()
        )
    assert driver.calls == []


async def test_an_update_with_a_changed_store_key_is_refused_in_plain_words() -> None:
    driver = FakeDriver()
    other_key = settings(store_key=SecretStr("j" * 32))
    with pytest.raises(Refused, match="STORE_KEY") as caught:
        await lifecycle.update(
            cast(AsyncSession, FakeSession()), driver, app_row("stopped"), RECIPE, [], other_key
        )
    assert caught.value.status == 409
    assert driver.calls == []


async def test_a_reinstall_with_a_changed_store_key_makes_no_row_and_no_container() -> None:
    session, driver = FakeSession(), FakeDriver()
    other_key = settings(store_key=SecretStr("j" * 32))
    with pytest.raises(Refused, match="STORE_KEY"):
        await lifecycle.install(
            cast(AsyncSession, session),
            driver,
            APP,
            RECIPE,
            [],
            app_row(status="removed"),
            other_key,
        )
    assert session.added == []
    assert driver.calls == []


async def test_a_busy_row_inside_the_limit_cannot_be_removed() -> None:
    with pytest.raises(Refused, match="busy"):
        await lifecycle.remove(
            cast(AsyncSession, FakeSession()), FakeDriver(), app_row("installing"), False
        )


async def test_a_row_left_busy_by_a_crash_can_be_removed_after_the_limit() -> None:
    old = app_row("installing", updated_at=datetime.now(UTC) - timedelta(hours=2))
    driver = FakeDriver()
    row = await lifecycle.remove(cast(AsyncSession, FakeSession()), driver, old, erase_data=False)
    assert row.status == "removed"
    assert ("remove", "store-listmonk-app") in driver.calls


HEALTHY = Recipe(
    slug="listmonk",
    front="web",
    secrets=(Secret("DB_PASSWORD"),),
    services=(
        Service(
            name="web",
            image="listmonk/listmonk:v5.0.0",
            port=9000,
            volumes=(("conf", "/etc/app"),),
            secrets=("DB_PASSWORD",),
            depends_on=("db",),
            files=(ConfigFile("conf", "app.toml", 'pass = "{DB_PASSWORD}"'),),
        ),
        Service(
            name="db",
            image="postgres:16.4",
            volumes=(("data", "/var/lib/postgresql"),),
            secrets=("DB_PASSWORD",),
            health=Health(("pg_isready",)),
        ),
    ),
)


def no_pause(pauses: list[float]) -> Callable[[float], Awaitable[None]]:
    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    return pause


async def test_services_start_after_what_they_wait_for_and_their_files_come_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle, "_pause", no_pause([]))
    driver = FakeDriver()
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), driver, APP, HEALTHY, [], None, settings()
    )
    assert row.status == "running"
    assert [call for call in driver.calls if call[0] in ("run", "write_file")] == [
        ("run", "store-listmonk-db"),
        ("write_file", "store-listmonk-conf/app.toml"),
        ("run", "store-listmonk-web"),
    ]


async def test_a_health_check_is_waited_for_before_the_next_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(lifecycle, "_pause", no_pause(pauses))
    driver = FakeDriver(health=["starting", "starting", "healthy"])
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), driver, APP, HEALTHY, [], None, settings()
    )
    assert row.status == "running"
    assert pauses == [lifecycle.HEALTH_PAUSE_S, lifecycle.HEALTH_PAUSE_S]


async def test_an_unhealthy_service_fails_the_install_in_plain_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle, "_pause", no_pause([]))
    driver = FakeDriver(health=["unhealthy"])
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), driver, APP, HEALTHY, [], None, settings()
    )
    assert row.status == "failed"
    assert row.last_error == "The service db did not pass its health check."
    assert ("run", "store-listmonk-web") not in driver.calls


async def test_a_service_that_never_turns_healthy_is_refused_after_the_tries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(lifecycle, "_pause", no_pause(pauses))
    driver = FakeDriver(health=["starting"] * lifecycle.HEALTH_TRIES)
    row = await lifecycle.install(
        cast(AsyncSession, FakeSession()), driver, APP, HEALTHY, [], None, settings()
    )
    assert row.status == "failed"
    assert row.last_error == "The service db did not pass its health check."
    assert len(pauses) == lifecycle.HEALTH_TRIES


async def test_an_update_adds_a_secret_that_a_newer_recipe_needs() -> None:
    row = app_row()
    newer = dataclasses.replace(RECIPE, secrets=(*RECIPE.secrets, Secret("NEW_ONE")))
    row = await lifecycle.update(
        cast(AsyncSession, FakeSession()), FakeDriver(), row, newer, [], settings()
    )
    assert row.status == "running"
    values = plan.open_secrets(KEY, row.sealed_secrets or "")
    assert values["APP_SECRET"] == "s1"
    assert len(values["NEW_ONE"]) > 0


async def test_a_remove_takes_the_app_network_with_its_containers() -> None:
    driver = FakeDriver()
    await lifecycle.remove(
        cast(AsyncSession, FakeSession()), driver, app_row("stopped"), erase_data=False
    )
    assert ("network_remove", "store-listmonk") in driver.calls
    assert ("volume_remove", "store-listmonk-data") not in driver.calls

"""The store's actions on one install: install, update, stop, start and remove.

Install, update and remove save an intermediate status before they call the driver, so that a
crash leaves a status the owner can see. A failure is saved as the status "failed" with a plain
sentence. A secret, a stack trace or a driver message that is not a plain sentence is never saved
or shown.

After a commit the row's attributes are not read again, because an async session cannot load
them there. Each action takes copies of what it needs before it saves.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.containers.errors import ContainerError
from app.store import plan
from app.store.catalogue import App
from app.store.driver import Driver, remove_if_there, volume_remove_if_there
from app.store.recipe_types import Recipe, Service
from app.store.recipes import start_order
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp

log = logging.getLogger("app.store")
BUSY = ("installing", "updating", "removing")
# A busy row that has not changed for this long was cut off by a crash, so it can be acted on.
# A pull that takes longer than this can, in theory, be raced by a second action (not confirmed).
STUCK_AFTER = timedelta(minutes=30)
UNKNOWN_FAILURE = "The app did not finish. The server log has the details."
TAKEN = "This app is already installed."
BUSY_SENTENCE = "This app is busy. Wait until it finishes, then try again."
NEW_LAYOUT = (
    "The new recipe changes this app's containers, volumes or ports, "
    "so it cannot be updated in place. Remove it, then install it again."
)
# A service with a health check gets this many looks, HEALTH_PAUSE_S apart, before it is refused.
HEALTH_TRIES = 60
HEALTH_PAUSE_S = 5.0

Step = Callable[[], Awaitable[None]]


async def _save(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as error:
        await session.rollback()
        raise Refused(TAKEN) from error


async def _attempt(session: AsyncSession, row: StoreApp, action: str, work: Step) -> bool:
    """Runs the driver steps. On failure the row is saved as failed, and False is returned.

    A refusal and a driver error are both plain sentences, so they are shown. Anything else is not.
    """
    try:
        await work()
    except (Refused, ContainerError) as error:
        row.last_error = str(error)
        row.status = "failed"
        await _save(session)
        return False
    except Exception as error:  # every other failure becomes the same plain sentence
        log.warning("store %s failed: %s", action, type(error).__name__)
        row.last_error = UNKNOWN_FAILURE
        row.status = "failed"
        await _save(session)
        return False
    return True


def _not_busy(row: StoreApp, now: datetime | None = None) -> None:
    """Refuses a row that is mid-step, unless a crash left it busy for over STUCK_AFTER."""
    if row.status not in BUSY:
        return
    clock = now or datetime.now(UTC)
    if row.updated_at is not None and clock - row.updated_at > STUCK_AFTER:
        return
    raise Refused(BUSY_SENTENCE)


async def _pull(driver: Driver, images: list[str]) -> None:
    for image in dict.fromkeys(images):
        await driver.image_pull(image)


async def _each(driver: Driver, refs: list[str], action: Callable[[str], Awaitable[Any]]) -> None:
    for ref in refs:
        await action(ref)


async def _remove_all(driver: Driver, names: list[str]) -> None:
    """Removes the containers of the given short names, in the order given. One already gone is not
    an error."""
    for name in names:
        await remove_if_there(driver, plan.ref(name))


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _wait_healthy(driver: Driver, ref: str, service: Service) -> None:
    """Waits until a service with a health check reports healthy, or refuses in plain words."""
    if service.health is None:
        return
    for _ in range(HEALTH_TRIES):
        state = (await driver.inspect(ref)).get("health", "")
        if state == "healthy":
            return
        if state == "unhealthy":
            break
        await _pause(HEALTH_PAUSE_S)
    raise Refused(f"The service {service.name} did not pass its health check.")


async def _bring_up(
    driver: Driver, slug: str, recipe: Recipe, ports: dict[str, int], secrets: dict[str, str]
) -> None:
    """Starts every service in order, each after its files are written and its waits are met."""
    for service in start_order(recipe.services):
        for write in plan.file_writes(slug, recipe, service, ports, secrets):
            await driver.write_file(write.volume, write.path, write.content)
        await driver.run(plan.run_spec(slug, recipe, service, ports, secrets))
        ref = plan.ref(plan.container_name(slug, service.name))
        await _wait_healthy(driver, ref, service)


def _secrets_for(recipe: Recipe, previous: StoreApp | None, key: str) -> dict[str, str]:
    """The secrets kept from the last install when its data was kept, new ones for the rest.

    A secret that a newer recipe added is made now, so an update can use it.
    """
    kept: dict[str, str] = {}
    if previous is not None and previous.sealed_secrets:
        kept = plan.open_secrets(key, previous.sealed_secrets)
    fresh = plan.make_secrets(recipe)
    return {name: kept.get(name, fresh[name]) for name in fresh}


async def install(
    session: AsyncSession,
    driver: Driver,
    app: App,
    recipe: Recipe,
    live: list[StoreApp],
    previous: StoreApp | None,
    settings: StoreSettings,
) -> StoreApp:
    need = plan.memory_of(recipe)
    plan.check_room(live, need, settings)
    key = settings.store_key.get_secret_value()
    secrets = _secrets_for(recipe, previous, key)
    ports = plan.ports_for(
        recipe, [port for row in live for port in row.ports.values()], settings.store_first_port
    )
    sizes = plan.volume_sizes(app.slug, recipe)
    row = StoreApp(
        slug=app.slug,
        name=app.name,
        status="installing",
        services=plan.all_containers(app.slug, recipe),
        volumes=list(sizes),
        images=[service.image for service in recipe.services],
        ports=ports,
        memory_mb=need,
        sealed_secrets=plan.seal_secrets(key, secrets),
    )
    session.add(row)
    await _save(session)

    async def work() -> None:
        await _pull(driver, [service.image for service in recipe.services])
        await driver.network_create(plan.network_name(app.slug))
        for volume, size in sizes.items():
            await driver.volume_create(volume, size)
        await _bring_up(driver, app.slug, recipe, ports, secrets)

    if await _attempt(session, row, "install", work):
        row.status = "running"
        row.last_error = None
        await _save(session)
    return row


async def update(
    session: AsyncSession,
    driver: Driver,
    row: StoreApp,
    recipe: Recipe,
    others: list[StoreApp],
    settings: StoreSettings,
) -> StoreApp:
    _not_busy(row)
    # Checked before any driver call: a changed layout would otherwise fail half way, after the
    # old containers are removed.
    if not plan.layout_matches(row, recipe):
        raise Refused(NEW_LAYOUT)
    need = plan.memory_of(recipe)
    plan.check_room(others, need, settings)
    if not row.sealed_secrets:
        raise Refused("The secrets of this app are gone. Remove it and install it again.")
    key = settings.store_key.get_secret_value()
    secrets = _secrets_for(recipe, row, key)
    sealed = plan.seal_secrets(key, secrets)
    slug, containers, ports = row.slug, list(row.services), dict(row.ports)
    was_running = row.status == "running"
    row.status = "updating"
    row.sealed_secrets = sealed
    await _save(session)

    async def work() -> None:
        await _pull(driver, [service.image for service in recipe.services])
        await _remove_all(driver, list(reversed(containers)))
        await _bring_up(driver, slug, recipe, ports, secrets)
        if not was_running:
            await _each(driver, [plan.ref(c) for c in reversed(containers)], driver.stop)

    if await _attempt(session, row, "update", work):
        row.status = "running" if was_running else "stopped"
        row.images = [service.image for service in recipe.services]
        row.memory_mb = need
        row.last_error = None
        await _save(session)
    return row


async def stop(session: AsyncSession, driver: Driver, row: StoreApp) -> StoreApp:
    _not_busy(row)
    if row.status == "stopped":
        return row
    if row.status != "running":
        raise Refused("Only a running app can be stopped.")
    refs = [plan.ref(c) for c in reversed(row.services)]

    async def work() -> None:
        await _each(driver, refs, driver.stop)

    if await _attempt(session, row, "stop", work):
        row.status = "stopped"
        row.last_error = None
        await _save(session)
    return row


async def start(
    session: AsyncSession,
    driver: Driver,
    row: StoreApp,
    others: list[StoreApp],
    settings: StoreSettings,
) -> StoreApp:
    _not_busy(row)
    if row.status == "running":
        return row
    if row.status != "stopped":
        raise Refused("Only a stopped app can be started.")
    plan.check_room(others, row.memory_mb, settings)
    refs = [plan.ref(c) for c in row.services]

    async def work() -> None:
        await _each(driver, refs, driver.start)

    if await _attempt(session, row, "start", work):
        row.status = "running"
        row.last_error = None
        await _save(session)
    return row


async def remove(
    session: AsyncSession, driver: Driver, row: StoreApp, erase_data: bool
) -> StoreApp:
    """Removes the containers. Volumes stay unless `erase_data`, and then the secrets go too."""
    _not_busy(row)
    if row.status == "removed":
        raise Refused("This app was already removed.", status=404)
    slug, containers, volumes = row.slug, list(reversed(row.services)), list(row.volumes)
    row.status = "removing"
    await _save(session)

    async def work() -> None:
        await _remove_all(driver, containers)
        await driver.network_remove(plan.network_name(slug))
        if erase_data:
            for volume in volumes:
                await volume_remove_if_there(driver, volume)

    if await _attempt(session, row, "remove", work):
        row.status = "removed"
        row.last_error = None
        if erase_data:
            row.sealed_secrets = None
        await _save(session)
    return row

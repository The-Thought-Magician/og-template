"""Plans an install: names, volumes, ports, secrets, files, room, and the specs sent to the driver.

Names are made from the slug, so that a reinstall finds the data that was kept. All services of one
app share one network, named after the slug, so they reach each other by their Docker names.
The driver adds its own prefix to every name it makes, so a short name in a spec and the full name
that a call acts on differ by that prefix. The rows keep the short names.
"""

import base64
import json
import re
import secrets as token_source
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from cryptography.fernet import InvalidToken

from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import ContainerSpec, HealthCheck
from app.seal import seal, unseal
from app.store.recipe_types import PLACEHOLDER, Recipe, Service
from app.store.recipes import start_order
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp

PURPOSE = "store"
# Statuses whose containers use memory. A stopped app uses none.
RUNNING = ("installing", "running", "updating")


@dataclass(frozen=True)
class FileWrite:
    volume: str
    path: str
    content: str


@cache
def prefix() -> str:
    """The name prefix the driver adds. Read from the same settings the driver reads, so they
    agree."""
    return ContainerSettings().container_name_prefix


def ref(short: str) -> str:
    """The full Docker name of one of our containers, which the calls that act on it take."""
    return prefix() + short


def plain(slug: str) -> str:
    """The driver takes only lower-case letters, digits and dashes in a name, so a dot in a slug
    becomes a dash."""
    return slug.replace(".", "-")


def container_name(slug: str, service: str) -> str:
    """The short name of one service's container, as the driver takes it in a spec."""
    return f"store-{plain(slug)}-{service}"


def host_name(slug: str, service: str) -> str:
    """The name another service of the app reaches this one by: the service name, given as an alias
    on the app's network."""
    return service


def network_name(slug: str) -> str:
    return f"store-{plain(slug)}"


def volume_name(slug: str, short: str) -> str:
    """Volumes are named by the app and the short name, so services that share one share it."""
    return f"store-{plain(slug)}-{short}"


def volume_sizes(slug: str, recipe: Recipe) -> dict[str, int]:
    """Each volume's declared size in MB: the largest disk of the services that mount it."""
    sizes: dict[str, int] = {}
    for service in recipe.services:
        for short, _ in service.volumes:
            name = volume_name(slug, short)
            sizes[name] = max(sizes.get(name, 0), service.disk_mb)
    return sizes


def all_volumes(slug: str, recipe: Recipe) -> list[str]:
    return list(volume_sizes(slug, recipe))


def all_containers(slug: str, recipe: Recipe) -> list[str]:
    """Short container names in start order. A stop or remove goes through this list backwards."""
    return [container_name(slug, service.name) for service in start_order(recipe.services)]


def ports_for(recipe: Recipe, used: Iterable[int], first: int) -> dict[str, int]:
    """Each service that shows a port gets the next free one from `first`, on 127.0.0.1 only."""
    taken = set(used)
    ports: dict[str, int] = {}
    port = first
    for service in recipe.services:
        if service.port is None:
            continue
        while port in taken:
            port += 1
        if port > 65535:
            raise Refused("No free port is left for the store on this machine.", status=503)
        ports[service.name] = port
        taken.add(port)
    return ports


def make_value(kind: str) -> str:
    """One secret value of the given kind. See recipe_types.SECRET_KINDS."""
    if kind == "key32":
        return token_source.token_urlsafe(24)
    if kind == "base64-32":
        return base64.b64encode(token_source.token_bytes(32)).decode()
    if kind == "hex-32":
        return token_source.token_bytes(32).hex()
    if kind == "hex-16":
        return token_source.token_bytes(16).hex()
    return token_source.token_urlsafe(32)


def make_secrets(recipe: Recipe) -> dict[str, str]:
    return {secret.name: make_value(secret.kind) for secret in recipe.secrets}


def seal_secrets(key: str, values: dict[str, str]) -> str:
    return seal(key, PURPOSE, json.dumps(values, sort_keys=True))


KEY_CHANGED = (
    "The secrets kept for this app cannot be opened with STORE_KEY. "
    "Put back the key that sealed them."
)


def open_secrets(key: str, sealed: str) -> dict[str, str]:
    """Opens the sealed secrets. A wrong key is a plain refusal, not a server error."""
    try:
        values: dict[str, str] = json.loads(unseal(key, PURPOSE, sealed))
    except (InvalidToken, ValueError) as error:
        raise Refused(KEY_CHANGED, status=409) from error
    return values


def resolve(
    text: str, slug: str, recipe: Recipe, ports: dict[str, int], secrets: dict[str, str]
) -> str:
    """Fills in the placeholders of a value. The recipe checks every name before this runs."""

    def fill(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "ADDRESS":
            return f"http://127.0.0.1:{ports[recipe.front]}"
        if key.startswith("HOST:"):
            return host_name(slug, key[5:])
        return secrets[key]

    return PLACEHOLDER.sub(fill, text)


def file_writes(
    slug: str, recipe: Recipe, service: Service, ports: dict[str, int], secrets: dict[str, str]
) -> list[FileWrite]:
    return [
        FileWrite(
            volume_name(slug, file.volume),
            file.path,
            resolve(file.content, slug, recipe, ports, secrets),
        )
        for file in service.files
    ]


def layout_matches(row: StoreApp, recipe: Recipe) -> bool:
    """True when the row's containers, volumes and ports are the ones the recipe makes now."""
    return (
        list(row.services) == all_containers(row.slug, recipe)
        and list(row.volumes) == all_volumes(row.slug, recipe)
        and set(row.ports) == {s.name for s in recipe.services if s.port is not None}
    )


def run_spec(
    slug: str,
    recipe: Recipe,
    service: Service,
    ports: dict[str, int],
    secrets: dict[str, str],
) -> ContainerSpec:
    env = {key: resolve(value, slug, recipe, ports, secrets) for key, value in service.env}
    env |= {name: secrets[name] for name in service.secrets}
    published = {service.port: ports[service.name]} if service.port is not None else {}
    health = None
    if service.health is not None:
        check = service.health
        health = HealthCheck(
            command=check.command,
            interval_s=check.interval_s,
            timeout_s=check.timeout_s,
            retries=check.retries,
        )
    return ContainerSpec(
        name=container_name(slug, service.name),
        image=service.image,
        memory_mb=service.memory_mb,
        cpus=service.cpus,
        pids=service.pids,
        disk_mb=service.disk_mb,
        command=service.command,
        env=env,
        ports=published,
        mounts={volume_name(slug, short): path for short, path in service.volumes},
        network=network_name(slug),
        # The service's own name, so a recipe that calls its database "db" finds it.
        aliases=(service.name,),
        after=tuple(container_name(slug, name) for name in service.depends_on),
        health=health,
    )


def memory_of(recipe: Recipe) -> int:
    return sum(service.memory_mb for service in recipe.services)


def check_room(rows: Iterable[StoreApp], need_mb: int, settings: StoreSettings) -> None:
    """Refuses when the store is full, or when the new app would pass the memory limit.

    `rows` are the live rows, the ones not removed. The app itself is left out by the caller.
    """
    live = list(rows)
    if len(live) >= settings.store_max_installs:
        raise Refused("The store is full. Remove an app, or raise STORE_MAX_INSTALLS.")
    used = sum(row.memory_mb for row in live if row.status in RUNNING)
    if used + need_mb > settings.store_memory_mb:
        raise Refused(
            "Not enough memory is left for this app. Stop an app, or raise STORE_MEMORY_MB."
        )

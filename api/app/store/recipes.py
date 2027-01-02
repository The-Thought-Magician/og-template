"""How each catalogue app runs: its services, images, ports, volumes, secrets and checks.

A recipe is made only from a compose file that was read and checked against the app's own docs.
RECIPES gathers the recipes of the eight groups, one file each (recipes_<group>.py).
An app without a recipe is refused with a plain sentence. See docs/store.md.

Values may hold placeholders, written in braces, that are filled in at install:
- {NAME} is a secret of the recipe, made at install and kept sealed;
- {HOST:service} is the name another service of the same app reaches it by;
- {ADDRESS} is the app's own address on 127.0.0.1, the port of the recipe's front service.
In an environment value any other brace is refused. A config file may hold other braces, as JSON
and brace-style files do, because only the placeholders above are filled in.
"""

import re

from app.store import recipes_automation_ai as _automation_ai
from app.store import recipes_billing_accounts as _billing_accounts
from app.store import recipes_chat_meetings as _chat_meetings
from app.store import recipes_customers_support as _customers_support
from app.store import recipes_files_forms_signing as _files_forms_signing
from app.store import recipes_marketing_analytics as _marketing_analytics
from app.store import recipes_projects_docs_tables as _projects_docs_tables
from app.store import recipes_shops_websites as _shops_websites
from app.store.catalogue import find
from app.store.recipe_types import PLACEHOLDER, SECRET_KINDS, Recipe, Service

SERVICE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# The names the driver accepts for environment values: letters, digits and underscores, no dots.
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
VOLUME = re.compile(r"^[a-z][a-z0-9-]{0,20}$")
# The same shape as the driver's path rule, so a path the store accepts is one the driver accepts.
MOUNT_PATH = re.compile(r"^/[A-Za-z0-9._/-]{0,254}$")
FILE_PATH = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
RESERVED_PATHS = frozenset({"/", "/proc", "/sys", "/dev", "/run", "/var/run"})
# The driver's limits: a name is 40 characters at most, and a container takes 4 volumes.
MAX_NAME = 40
MAX_MOUNTS = 4
MAX_SERVICES = 8
MAX_COMMAND = 32
MAX_VALUE = 2048
MAX_FILE = 16384
MAX_FIRST_LOGIN = 400


def placeholders(text: str) -> list[str]:
    """The placeholders in an environment value. Any other brace is refused, so nothing is left half
    filled."""
    found = PLACEHOLDER.findall(text)
    # A shell or compose style ${NAME} is refused even though its inner part looks like a name.
    if "${" in text or text.count("{") != len(found) or text.count("}") != len(found):
        raise ValueError("A value has a brace that is not a known placeholder.")
    return found


def file_placeholders(text: str) -> list[str]:
    """The placeholders in a config file. Other braces stay, so JSON and brace-style files are
    written as they are."""
    if "${" in text:
        raise ValueError("A file has a shell-style ${ that is not allowed.")
    return PLACEHOLDER.findall(text)


def _check_volumes(service: Service) -> None:
    shorts = [short for short, _ in service.volumes]
    if len(shorts) > MAX_MOUNTS:
        raise ValueError(f"{service.name} mounts more than {MAX_MOUNTS} volumes.")
    if len(set(shorts)) != len(shorts):
        raise ValueError(f"Volume {shorts[0]!r} of {service.name} is named twice.")
    for short, path in service.volumes:
        if not VOLUME.match(short) or not MOUNT_PATH.match(path) or ".." in path.split("/"):
            raise ValueError(f"Volume {short!r} of {service.name} is not allowed.")
        if path in RESERVED_PATHS or "//" in path:
            raise ValueError(f"Volume {short!r} of {service.name} is at a system folder.")


def _check_names(service: Service) -> None:
    if not SERVICE.match(service.name):
        raise ValueError(f"Service name {service.name!r} is not plain letters and dashes.")
    names = {key for key, _ in service.env} | set(service.secrets)
    if len(names) != len(service.env) + len(service.secrets):
        raise ValueError(f"A value is named twice in {service.name}.")
    if not all(ENV_KEY.match(key) for key, _ in service.env) or not all(
        ENV_NAME.match(name) for name in service.secrets
    ):
        raise ValueError(f"A value name in {service.name} is not a name the store passes.")
    for _, value in service.env:
        if len(value) > MAX_VALUE:
            raise ValueError(f"A value of {service.name} is too long.")
        placeholders(value)


def _check_run(service: Service) -> None:
    if len(service.command) > MAX_COMMAND or not all(
        0 < len(arg) <= 512 and "\0" not in arg for arg in service.command
    ):
        raise ValueError(f"The command of {service.name} is not a short list of plain words.")
    for name in service.depends_on:
        if not SERVICE.match(name) or name == service.name:
            raise ValueError(f"{service.name} names a service it cannot wait for.")
    health = service.health
    if health is not None and not (
        health.command
        and all(0 < len(arg) <= 512 and "\0" not in arg for arg in health.command)
        and 5 <= health.interval_s <= 300
        and 1 <= health.timeout_s < health.interval_s
        and 1 <= health.retries <= 10
    ):
        raise ValueError(f"The health check of {service.name} is not allowed.")


def _check_files(service: Service) -> None:
    shorts = {short for short, _ in service.volumes}
    for file in service.files:
        if file.volume not in shorts:
            raise ValueError(f"A file of {service.name} is written to no volume of it.")
        parts = file.path.split("/")
        if not FILE_PATH.match(file.path) or file.path.startswith("/") or ".." in parts:
            raise ValueError(f"The file path {file.path!r} of {service.name} is not allowed.")
        if len(file.content.encode()) > MAX_FILE:
            raise ValueError(f"A file of {service.name} is too big.")
        file_placeholders(file.content)


def check_service(service: Service) -> None:
    _check_names(service)
    if not IMAGE.match(service.image) or service.image.endswith(":latest"):
        raise ValueError(f"Image {service.image!r} needs a real tag, not latest or a variable.")
    if service.port is not None and not 1 <= service.port <= 65535:
        raise ValueError(f"Port {service.port} of {service.name} is not a port.")
    _check_volumes(service)
    _check_run(service)
    _check_files(service)
    if not (64 <= service.memory_mb <= 2048 and 0.1 <= service.cpus <= 2):
        raise ValueError(f"Memory or CPU of {service.name} is outside the allowed range.")
    if not (16 <= service.pids <= 512 and 256 <= service.disk_mb <= 10240):
        raise ValueError(f"Processes or disk of {service.name} is outside the allowed range.")


def _check_fit(recipe: Recipe) -> None:
    """The names the driver makes from the slug must fit its name length."""
    names = [f"store-{recipe.slug}"]
    names += [f"store-{recipe.slug}-{service.name}" for service in recipe.services]
    names += [
        f"store-{recipe.slug}-{short}"
        for service in recipe.services
        for short, _ in service.volumes
    ]
    if any(len(name) > MAX_NAME for name in names):
        raise ValueError(f"A name of {recipe.slug} is longer than the driver allows.")


def secret_names(recipe: Recipe) -> list[str]:
    return [secret.name for secret in recipe.secrets]


def start_order(services: tuple[Service, ...]) -> tuple[Service, ...]:
    """Services with their dependencies first. Ties keep the recipe's order.

    Raises ValueError when two services wait for each other, or for a service that is not there.
    """
    placed: set[str] = set()
    pending = list(services)
    ordered: list[Service] = []
    while pending:
        ready = [service for service in pending if set(service.depends_on) <= placed]
        if not ready:
            raise ValueError("Services wait for each other, so they cannot be started in order.")
        first = ready[0]
        ordered.append(first)
        placed.add(first.name)
        pending.remove(first)
    return tuple(ordered)


def _check_secrets(recipe: Recipe) -> None:
    names = secret_names(recipe)
    if len(set(names)) != len(names) or not all(ENV_NAME.match(name) for name in names):
        raise ValueError(f"{recipe.slug} names a secret twice or not in upper case.")
    if any(secret.kind not in SECRET_KINDS for secret in recipe.secrets):
        raise ValueError(f"{recipe.slug} has a secret of a kind that is not known.")
    for service in recipe.services:
        if not set(service.secrets) <= set(names):
            raise ValueError(f"{service.name} uses a secret the recipe does not make.")


def _check_links(recipe: Recipe) -> None:
    by_name = {service.name: service for service in recipe.services}
    front = by_name.get(recipe.front)
    if front is None or front.port is None:
        raise ValueError(f"{recipe.slug} needs a front service that has a port.")
    known = set(secret_names(recipe))
    for service in recipe.services:
        for dependency in service.depends_on:
            if dependency not in by_name:
                raise ValueError(f"{service.name} waits for a service the app does not have.")
        for _, value in service.env:
            for found in placeholders(value):
                _check_placeholder(found, known, by_name)
        for file in service.files:
            for found in file_placeholders(file.content):
                _check_placeholder(found, known, by_name)
    start_order(recipe.services)


def _check_second(recipe: Recipe) -> None:
    """The second address is another service with a port, and it has words of its own."""
    if recipe.second is None:
        if recipe.second_label:
            raise ValueError(f"{recipe.slug} names a label but no second service.")
        return
    by_name = {service.name: service for service in recipe.services}
    second = by_name.get(recipe.second)
    if second is None or second.port is None or recipe.second == recipe.front:
        raise ValueError(
            f"{recipe.slug} needs a second service that is not the front and has a port."
        )
    if not (0 < len(recipe.second_label) <= 40 and not set(recipe.second_label) & set("{}")):
        raise ValueError(f"The second address of {recipe.slug} needs a short label.")


def _check_placeholder(found: str, known: set[str], services: dict[str, Service]) -> None:
    if found.startswith("HOST:"):
        if found[5:] not in services:
            raise ValueError(f"{found} names a service the app does not have.")
    elif found != "ADDRESS" and found not in known:
        raise ValueError(f"{{{found}}} is not a secret of the recipe.")


def _check_note(recipe: Recipe) -> None:
    note = recipe.first_login
    if note is not None and not (0 < len(note) <= MAX_FIRST_LOGIN and not set(note) & set("{}")):
        raise ValueError(f"The first-login note of {recipe.slug} is empty, too long or has braces.")


def check(recipe: Recipe) -> None:
    """Raises ValueError when a recipe is not allowed. Run in the tests for every recipe."""
    if find(recipe.slug) is None:
        raise ValueError(f"{recipe.slug} is not in the catalogue.")
    if not 1 <= len(recipe.services) <= MAX_SERVICES:
        raise ValueError(f"{recipe.slug} needs one to {MAX_SERVICES} services.")
    names = [service.name for service in recipe.services]
    if len(set(names)) != len(names):
        raise ValueError(f"{recipe.slug} names two services the same.")
    for service in recipe.services:
        check_service(service)
    _check_fit(recipe)
    _check_secrets(recipe)
    _check_links(recipe)
    _check_second(recipe)
    _check_note(recipe)


def _recipes_of(*groups: tuple[Recipe, ...]) -> dict[str, Recipe]:
    found = {recipe.slug: recipe for group in groups for recipe in group}
    if len(found) != sum(len(group) for group in groups):
        raise ValueError("Two recipes have the same slug.")
    return found


RECIPES: dict[str, Recipe] = _recipes_of(
    _customers_support.RECIPES,
    _billing_accounts.RECIPES,
    _shops_websites.RECIPES,
    _marketing_analytics.RECIPES,
    _automation_ai.RECIPES,
    _files_forms_signing.RECIPES,
    _chat_meetings.RECIPES,
    _projects_docs_tables.RECIPES,
)


def recipe_for(slug: str) -> Recipe | None:
    return RECIPES.get(slug)

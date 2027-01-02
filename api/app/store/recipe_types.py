"""The shapes of a recipe: services, secrets, checks and files. Checks live in recipes.py.

Kept apart so that each group's recipes_<group>.py can import the shapes without importing
recipes.py, which itself gathers those groups.
"""

import re
from dataclasses import dataclass

# A placeholder is {NAME} for a recipe secret, {HOST:service} or {ADDRESS}. See recipes.py.
PLACEHOLDER = re.compile(r"\{([A-Z][A-Z0-9_]{0,63}|HOST:[a-z][a-z0-9-]{0,20}|ADDRESS)\}")
# token: 43 url-safe characters. key32: 32 url-safe characters. base64-32 and hex-32: 32 bytes.
# hex-16: 16 bytes in hex, for apps that ask for a 16-byte key such as an AES IV.
SECRET_KINDS = ("token", "key32", "base64-32", "hex-32", "hex-16")


@dataclass(frozen=True)
class Secret:
    name: str
    # One of SECRET_KINDS. The kind sets the shape of the value, for apps that need one.
    kind: str = "token"


@dataclass(frozen=True)
class Health:
    # An argument list run inside the container. No shell is used.
    command: tuple[str, ...]
    interval_s: int = 10
    timeout_s: int = 5
    retries: int = 5


@dataclass(frozen=True)
class ConfigFile:
    # A volume short name of the same service, and a relative path inside that volume.
    volume: str
    path: str
    # The file's text. Placeholders are filled in at install; other braces are kept, so JSON and
    # brace-style files can be written as they are.
    content: str


@dataclass(frozen=True)
class Service:
    name: str
    # A literal image with a tag that is not "latest". No variables, so each run is the same.
    image: str
    # The port the app listens on inside the container. None when nothing is shown to the owner.
    port: int | None = None
    # (volume short name, path inside the container). A short name used by two services is
    # one volume that both services share.
    volumes: tuple[tuple[str, str], ...] = ()
    # Names of recipe secrets that are also passed as environment values of the same name.
    secrets: tuple[str, ...] = ()
    # Environment values. A value may hold placeholders.
    env: tuple[tuple[str, str], ...] = ()
    # Arguments that replace the image's own command. Plain values only, no placeholders.
    command: tuple[str, ...] = ()
    # Names of services that must start first, and be healthy when they have a check.
    depends_on: tuple[str, ...] = ()
    health: Health | None = None
    # Files written into a volume before the service starts.
    files: tuple[ConfigFile, ...] = ()
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 256
    disk_mb: int = 2048


@dataclass(frozen=True)
class Recipe:
    slug: str
    services: tuple[Service, ...]
    # The service the owner opens. It must have a port; {ADDRESS} is its address.
    front: str
    # Every secret the app needs, made at install. Any number of services may use one.
    secrets: tuple[Secret, ...] = ()
    # A plain sentence for the owner after the first install. It never holds a secret.
    first_login: str | None = None
    # A second service the owner opens, with a port, and the words that name it. Empty when there is
    # none.
    second: str | None = None
    second_label: str = ""
